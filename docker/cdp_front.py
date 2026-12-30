"""Publishes Chrome's loopback-only DevTools endpoint on 0.0.0.0 (serve.py's CDP port). Standard library only.

Chrome answers DevTools requests only when the Host header is an IP address or localhost, so a client in another
container that connects by name (http://clearcote:9222, the normal way in docker compose) got a 500. That check is
there against DNS rebinding: a web page whose own domain is made to resolve to this port. So it stays, and only
names no public web page can have are let through:

  - names without a dot (compose services, container names, host names)
  - names under .internal, which is reserved for private use (host.docker.internal)
  - the names in CC_ALLOWED_HOSTS, separated by commas (a Kubernetes service, a name on your own network)

For those the Host header is replaced on the way in, and put back in the addresses Chrome answers with. Every other
connection is passed on byte for byte, so Chrome still decides about it.
"""
import os
import re
import socket
import sys
import threading

HEAD_LIMIT = 64 * 1024
_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?$")


def parse_allowed(raw):
    return frozenset(n.strip().lower() for n in (raw or "").split(",") if n.strip())


def is_private_name(host, allowed=frozenset()):
    """True when ``host`` (a Host header value) is a name to answer for; False leaves it to Chrome."""
    m = re.match(r"([^:\[\]]+)(?::\d{1,5})?$", host.strip().lower())
    if not m:
        return False  # empty, malformed or IPv6
    name = m.group(1)
    if name in allowed:
        return True
    labels = name.split(".")
    if name == "localhost" or name.replace(".", "").isdigit() or not all(_LABEL.match(x) for x in labels):
        return False
    return len(labels) == 1 or labels[-1] == "internal"


def _header(head, name):
    """The values of header ``name`` in a request or response head (bytes)."""
    want = name.lower().encode()
    return [line.partition(b":")[2].strip() for line in head.split(b"\r\n")[1:]
            if line.partition(b":")[0].strip().lower() == want]


def _set_header(head, name, value):
    want = name.lower().encode()
    lines = head.split(b"\r\n")
    return b"\r\n".join(line if i == 0 or line.partition(b":")[0].strip().lower() != want
                        else name.encode() + b": " + value for i, line in enumerate(lines))


def _read_head(sock, buf):
    """(head including the blank line, the bytes after it), or (None, all bytes read) without a complete head."""
    while b"\r\n\r\n" not in buf:
        if len(buf) > HEAD_LIMIT:
            return None, buf
        data = sock.recv(65536)
        if not data:
            return None, buf
        buf += data
    end = buf.index(b"\r\n\r\n") + 4
    return buf[:end], buf[end:]


def _read_body(sock, buf, length):
    while len(buf) < length:
        data = sock.recv(65536)
        if not data:
            raise OSError("closed inside a body")
        buf += data
    return buf[:length], buf[length:]


def _length(head):
    values = _header(head, "Content-Length")
    return int(values[0]) if len(values) == 1 and values[0].isdigit() else None


def _pump(src, dst):
    try:
        while True:
            data = src.recv(262144)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    try:
        dst.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def _splice(a, b):
    back = threading.Thread(target=_pump, args=(b, a), daemon=True)
    back.start()
    _pump(a, b)
    back.join()


def _named(client, chrome, head, rest, target):
    """HTTP on a connection made by name: swap the Host going in and coming back, until a WebSocket starts."""
    while head is not None:
        name = (_header(head, "Host") or [target])[0]
        length = _length(head) or 0
        body, rest = _read_body(client, rest, length)
        chrome.sendall(_set_header(head, "Host", target) + body)
        if _header(head, "Upgrade"):
            if rest:
                chrome.sendall(rest)
            return _splice(client, chrome)
        answer, extra = _read_head(chrome, b"")
        size = _length(answer) if answer else None
        if size is None:  # not something Chrome's DevTools server sends; hand it over as it is
            client.sendall((answer or b"") + extra)
            return _splice(client, chrome)
        body, _ = _read_body(chrome, extra, size)
        body = body.replace(target, name)
        client.sendall(_set_header(answer, "Content-Length", str(len(body)).encode()) + body)
        head, rest = _read_head(client, rest)


def handle(client, chrome_port, allowed=frozenset()):
    chrome = None
    try:
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        chrome = socket.create_connection(("127.0.0.1", chrome_port))
        chrome.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        head, rest = _read_head(client, b"")
        hosts = _header(head, "Host") if head else []
        if len(hosts) == 1 and is_private_name(hosts[0].decode("latin-1"), allowed):
            _named(client, chrome, head, rest, b"127.0.0.1:%d" % chrome_port)
        else:
            chrome.sendall((head or b"") + rest)
            _splice(client, chrome)
    except (OSError, ValueError):
        pass
    finally:
        for s in (client, chrome):
            if s is not None:
                s.close()


def serve(listener, chrome_port, allowed=frozenset()):
    while True:
        client, _ = listener.accept()
        threading.Thread(target=handle, args=(client, chrome_port, allowed), daemon=True).start()


def _exit_with_parent():
    """serve.py holds the other end of our stdin: it closes when serve.py ends, however it ends."""
    sys.stdin.buffer.read()
    os._exit(0)


if __name__ == "__main__":
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    _listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    _listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    _listener.bind(("0.0.0.0", int(sys.argv[1])))  # noqa: S104 -- publishing it is the point
    _listener.listen(128)
    serve(_listener, int(sys.argv[2]), parse_allowed(sys.argv[3] if len(sys.argv) > 3 else ""))
