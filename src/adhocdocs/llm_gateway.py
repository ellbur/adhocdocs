"""The host-side Anthropic gateway for OpenCode sessions.

The container has no network and no API key. Its OpenCode talks HTTP to
``127.0.0.1:3129``, which a relay inside the session forwards to this
process on ``llm.sock`` (a Unix socket, or a token-checked endpoint on
Windows and macOS: :mod:`adhocdocs.endpoint`). For each request this
gateway:

- strips whatever ``x-api-key`` the container sent and inserts the user's
  real key from the host store (:mod:`adhocdocs.keys`),
- forwards over TLS to ``https://api.anthropic.com``, preserving streaming
  responses byte for byte as they arrive,
- records a summary (path, status, bytes each way, duration) in the
  matter's audit log, outside the container's reach.

Only HTTP is accepted, so the session needs no general HTTPS proxy. The
gateway never logs headers, keys or bodies.

    python -m adhocdocs.llm_gateway --unix <sockets>/llm.sock [--audit DIR --session ID]
"""

import argparse
import asyncio
import json
import ssl
import sys
import time
from pathlib import Path

from . import keys

UPSTREAM_HOST = "api.anthropic.com"
UPSTREAM_PORT = 443
UPSTREAM_TLS = True
MAX_HEAD = 64 * 1024
MAX_BODY = 64 * 1024 * 1024
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}
AUDIT = None       # (AuditLog, session) when summaries go to the matter's log


def log(**kw):
    print(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **kw}), file=sys.stderr, flush=True)


def _record(**kw):
    if AUDIT:
        AUDIT[0].append(session=AUDIT[1], source="gateway", kind="model-request", **kw)


async def read_chunked(reader) -> bytes:
    out = bytearray()
    while True:
        line = await reader.readline()
        if not line:
            raise ValueError("truncated chunked body")
        size = int(line.split(b";", 1)[0].strip(), 16)
        if size == 0:
            while True:                       # trailer section
                trailer = await reader.readline()
                if trailer in (b"", b"\r\n", b"\n"):
                    return bytes(out)
        if len(out) + size > MAX_BODY:
            raise ValueError("request body too large")
        out += await reader.readexactly(size)
        await reader.readexactly(2)


async def read_request(reader):
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 60)
    if len(head) > MAX_HEAD:
        raise ValueError("request headers too large")
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ", 2)
    headers = []
    for line in lines[1:]:
        if line:
            name, _, value = line.partition(":")
            headers.append((name.strip(), value.strip()))
    body = b""
    lower = {n.lower(): v for n, v in headers}
    if "chunked" in lower.get("transfer-encoding", "").lower():
        body = await read_chunked(reader)
    elif lower.get("content-length"):
        n = int(lower["content-length"])
        if n > MAX_BODY:
            raise ValueError("request body too large")
        body = await reader.readexactly(n)
    return method, target, version, headers, body


def upstream_path(target: str) -> str:
    """Anthropic's API lives under /v1. Accept a client base URL with or
    without it, so either ``/messages`` or ``/v1/messages`` reaches it."""
    path = target if target.startswith("/") else "/" + target
    if path == "/v1" or path.startswith("/v1/"):
        return path
    return "/v1" + path


def request_head(method: str, path: str, version: str, headers, body: bytes, key: str) -> bytes:
    kept = []
    for name, value in headers:
        low = name.lower()
        if low in HOP_BY_HOP or low in ("host", "x-api-key", "authorization", "content-length", "accept-encoding"):
            continue
        kept.append((name, value))
    kept += [
        ("Host", host_header()),
        ("x-api-key", key),
        ("content-length", str(len(body))),
        ("accept-encoding", "identity"),
        ("connection", "close"),
    ]
    lines = [f"{method} {path} {version}"]
    lines += [f"{name}: {value}" for name, value in kept]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def set_upstream(url: str):
    """Forward to ``url`` (``http(s)://host[:port]``, no path) instead of the API."""
    from urllib.parse import urlsplit
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.path.strip("/"):
        raise SystemExit(f"--upstream needs http(s)://host[:port], not {url!r}")
    global UPSTREAM_HOST, UPSTREAM_PORT, UPSTREAM_TLS
    UPSTREAM_TLS = u.scheme == "https"
    UPSTREAM_HOST = u.hostname
    UPSTREAM_PORT = u.port or (443 if UPSTREAM_TLS else 80)


def host_header() -> str:
    default = 443 if UPSTREAM_TLS else 80
    return UPSTREAM_HOST if UPSTREAM_PORT == default else f"{UPSTREAM_HOST}:{UPSTREAM_PORT}"


async def open_upstream():
    if not UPSTREAM_TLS:
        return await asyncio.open_connection(UPSTREAM_HOST, UPSTREAM_PORT)
    ctx = ssl.create_default_context()
    return await asyncio.open_connection(UPSTREAM_HOST, UPSTREAM_PORT, ssl=ctx, server_hostname=UPSTREAM_HOST)


async def handle(reader, writer):
    peer = writer.get_extra_info("peername")
    started = time.monotonic()
    status = None
    sent = received = 0
    path = ""
    try:
        method, target, version, headers, body = await read_request(reader)
        path = upstream_path(target)
        sent = len(body)
        key = keys.get("anthropic")
        if not key:
            msg = b'{"error": "no Anthropic API key is configured on the host"}'
            writer.write(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(msg)).encode() + b"\r\nConnection: close\r\n\r\n" + msg)
            await writer.drain()
            status = 503
            _record(path=path, status=status, request_bytes=sent, response_bytes=0,
                    seconds=round(time.monotonic() - started, 3), error="no API key")
            return
        try:
            up_reader, up_writer = await asyncio.wait_for(open_upstream(), 30)
        except (OSError, asyncio.TimeoutError) as e:
            msg = json.dumps({"error": f"the host gateway could not reach {UPSTREAM_HOST}: {e}"}).encode()
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(msg)).encode() + b"\r\nConnection: close\r\n\r\n" + msg)
            await writer.drain()
            status = 502
            _record(path=path, status=status, request_bytes=sent, response_bytes=0,
                    seconds=round(time.monotonic() - started, 3), error=str(e))
            return
        head = request_head(method, path, version, headers, body, key)
        up_writer.write(head)
        await up_writer.drain()
        try:
            first = await asyncio.wait_for(up_reader.readuntil(b"\r\n\r\n"), 120)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError):
            first = b""
        if first:
            parts = first.split(b" ", 2)
            if len(parts) >= 2 and parts[1].isdigit():
                status = int(parts[1])
            writer.write(first)
            received += len(first)
            await writer.drain()
            # Forward the body as it arrives. With a Content-Length we know
            # where it ends even if the upstream ignores Connection: close;
            # chunked responses are passed through until the upstream closes.
            head_text = first.decode("latin-1", "replace")
            length = None
            for line in head_text.split("\r\n")[1:]:
                if line.lower().startswith("content-length:"):
                    try:
                        length = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        length = None
            remaining = length
            while remaining is None or remaining > 0:
                chunk = await up_reader.read(65536 if remaining is None else min(65536, remaining))
                if not chunk:
                    break
                writer.write(chunk)
                received += len(chunk)
                await writer.drain()
                if remaining is not None:
                    remaining -= len(chunk)
        else:
            msg = b'{"error": "the Anthropic API closed without a response"}'
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: application/json\r\nContent-Length: "
                         + str(len(msg)).encode() + b"\r\nConnection: close\r\n\r\n" + msg)
            await writer.drain()
            status = 502
            received = len(msg)
        up_writer.close()
        _record(path=path, status=status, request_bytes=sent, response_bytes=received,
                seconds=round(time.monotonic() - started, 3))
        log(path=path, status=status, request_bytes=sent, response_bytes=received,
            seconds=round(time.monotonic() - started, 3), peer=str(peer))
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
            ConnectionError, ValueError) as e:
        _record(path=path, status=status, request_bytes=sent, response_bytes=received,
                seconds=round(time.monotonic() - started, 3), error=f"{type(e).__name__}: {e}")
        log(path=path, error=f"{type(e).__name__}: {e}", peer=str(peer))
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def serve(path: str):
    from . import endpoint
    server, cleanup = await endpoint.start_server(handle, path, limit=MAX_HEAD)
    log(listening=path, upstream=f"{UPSTREAM_HOST}:{UPSTREAM_PORT}", tls=UPSTREAM_TLS)
    try:
        async with server:
            await server.serve_forever()
    finally:
        cleanup()


def main(argv=None):
    p = argparse.ArgumentParser(prog="adhoc-llm-gateway", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--unix", required=True, help="the socket (or endpoint file) to listen on")
    p.add_argument("--audit", help="the matter's audit directory")
    p.add_argument("--session", help="the session ID to record under")
    p.add_argument("--upstream", help="forward here instead of https://api.anthropic.com "
                   "(scheme://host[:port]; the web demo's key proxy)")
    a = p.parse_args(argv)
    if a.upstream:
        set_upstream(a.upstream)
    if a.audit:
        from .audit import AuditLog
        global AUDIT
        AUDIT = (AuditLog(Path(a.audit)), a.session)
    try:
        asyncio.run(serve(a.unix))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()