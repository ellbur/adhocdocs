"""The web demo's key proxy: the one place the Anthropic API key lives.

Each demo visit runs on a machine of its own, which a stranger is driving,
so the key cannot go there. The dispatcher asks this proxy for a visit
token, gives the token to the visit's machine in place of a key, and the
proxy adds the real key to each request on its way to Anthropic.

What a visit token can do:

- call ``POST /v1/messages`` and ``POST /v1/messages/count_tokens``, and
  nothing else of the API;
- use Claude Sonnet: a request for any other model is sent to Sonnet, one
  for a Haiku to Haiku (which Claude Code uses for small chores);
- not use server tools (web search, web fetch, code execution and the
  like, which bill outside tokens): they are taken out of the request, and
  ``mcp_servers`` and ``container`` are refused; priority and fast modes
  are taken out;
- spend up to its budget (default $2.50) before it expires (default 30
  minutes after it was made).

Over all visits, the proxy spends no more than its monthly cap (default
$50, from the first of the month UTC). Before a request goes out, the most
it could cost (its size and ``max_tokens`` at the highest rates) is set
aside, and a request that would take the month past the cap is refused;
when it finishes, its actual cost (from the ``usage`` Anthropic reports)
is counted. If the visitor hangs up partway, the proxy still reads the
response to its end so the cost it counts is the real one. A visit's own
budget is checked before each request, so a visit can go over by what is
in flight when it reaches its budget; the monthly cap cannot be passed.

Spending and visits are kept in SQLite, so a restart forgets nothing.
Run one machine only.

Endpoints:

    GET  /health
    POST /admin/visits           {"budget": 2.5, "minutes": 30, "note": ""}
    GET  /admin/visits/ID
    DELETE /admin/visits/ID
    GET  /admin/status
    GET  /visit                  what the visit's token has left
    POST /v1/messages[?beta=true]
    POST /v1/messages/count_tokens[?beta=true]

``/admin`` takes ``Authorization: Bearer <admin token>``; the rest take the
visit token as ``x-api-key`` (as Claude Code sends it) or a bearer token.
Errors are in the API's own shape, so Claude Code shows their message. A
visit that has ended or spent its budget, and a month at its cap, are
refused with 400: Claude Code shows that as it is, where a 403 reads
"Failed to authenticate", and does not retry it, as it would a 429.

Configuration, from the environment or the matching option:

    ANTHROPIC_API_KEY        the real key (required)
    KEYPROXY_ADMIN_TOKEN     the dispatcher's token (required)
    KEYPROXY_DB              the SQLite file (default /data/keyproxy.sqlite)
    KEYPROXY_MONTHLY_CAP     dollars a month (default 50)
    PORT                     to listen on (default 8080)

This file uses only the standard library, so its image needs nothing else.
"""

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import secrets
import signal
import sqlite3
import ssl
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"

# Dollars per million tokens: (prompt size up to, input, output, cache read).
# A cache write is 1.25x the input rate for five minutes, 2x for an hour.
# Haiku 5.5 costs more once the prompt is over 100K tokens.
PRICES = {
    SONNET: [(None, 2.00, 10.00, 0.10)],
    HAIKU: [(100_000, 0.10, 0.50, 0.01), (None, 0.50, 2.50, 0.05)],
}
WRITE_5M, WRITE_1H = 1.25, 2.0

DEFAULT_BUDGET = 2.50
DEFAULT_MINUTES = 30
MAX_BUDGET = 20.0
MAX_MINUTES = 24 * 60
PER_VISIT_IN_FLIGHT = 8
MAX_HEAD = 64 * 1024
MAX_BODY = 32 * 1024 * 1024
READ_TIMEOUT = 600
API_PATHS = {"/v1/messages", "/v1/messages/count_tokens"}
DROPPED_FIELDS = ("speed", "service_tier", "inference_geo")
REFUSED_FIELDS = ("mcp_servers", "container")
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}
REQUEST_DROP = HOP_BY_HOP | {"host", "x-api-key", "authorization", "content-length",
                             "accept-encoding", "expect"}
RESPONSE_DROP = {"connection", "keep-alive", "anthropic-organization-id"}


def log(**kw):
    print(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **kw}), file=sys.stderr, flush=True)


def month_of(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")


def model_for(asked) -> str:
    return HAIKU if "haiku" in str(asked).lower() else SONNET


def _rates(model: str, prompt: int):
    for limit, inp, out, read in PRICES[model]:
        if limit is None or prompt <= limit:
            return inp, out, read
    raise AssertionError("the last tier has no limit")


def cost(model: str, usage: dict) -> float:
    """Dollars for one response's ``usage``."""
    n = lambda k, d=usage: int(d.get(k) or 0)  # noqa: E731
    created = usage.get("cache_creation") or {}
    if created:
        w5, w1 = n("ephemeral_5m_input_tokens", created), n("ephemeral_1h_input_tokens", created)
    else:   # no breakdown: count them all at the hour's rate, the higher
        w5, w1 = 0, n("cache_creation_input_tokens")
    plain, read, out = n("input_tokens"), n("cache_read_input_tokens"), n("output_tokens")
    inp, outp, readp = _rates(model, plain + read + w5 + w1)
    return (plain * inp + w5 * inp * WRITE_5M + w1 * inp * WRITE_1H + read * readp + out * outp) / 1e6


def most_it_could_cost(model: str, body_bytes: int, max_tokens: int) -> float:
    """An upper estimate, set aside against the monthly cap while a request
    is out: the body as tokens at half a token a byte, all written to the
    hour's cache at the highest tier's rate, and ``max_tokens`` of output."""
    inp = max(t[1] for t in PRICES[model])
    out = max(t[2] for t in PRICES[model])
    return (body_bytes / 2 * inp * WRITE_1H + max_tokens * out) / 1e6


class Refused(Exception):
    def __init__(self, status: int, kind: str, message: str):
        super().__init__(message)
        self.status, self.kind, self.message = status, kind, message


def shape_request(body: bytes) -> tuple[bytes, str, int]:
    """The request as it goes to Anthropic: its model set to Sonnet (or
    Haiku), server tools taken out, priced modes dropped. Returns it with
    the model and ``max_tokens``."""
    try:
        req = json.loads(body)
    except ValueError:
        raise Refused(400, "invalid_request_error", "The request body is not JSON.")
    if not isinstance(req, dict):
        raise Refused(400, "invalid_request_error", "The request body is not a JSON object.")
    for field in REFUSED_FIELDS:
        if field in req:
            raise Refused(400, "invalid_request_error", f"The demo does not offer `{field}`.")
    for field in DROPPED_FIELDS:
        req.pop(field, None)
    model = req["model"] = model_for(req.get("model"))
    tools = req.get("tools")
    if isinstance(tools, list):
        kept = [t for t in tools if not (isinstance(t, dict) and t.get("type") not in (None, "custom"))]
        if len(kept) != len(tools):
            req["tools"] = kept
            if not kept:
                del req["tools"]
                req.pop("tool_choice", None)
    try:
        max_tokens = int(req.get("max_tokens") or 0)
    except (TypeError, ValueError):
        raise Refused(400, "invalid_request_error", "max_tokens is not a number.")
    return json.dumps(req, separators=(",", ":"), ensure_ascii=False).encode(), model, max_tokens


class Store:
    """Visits, what each has spent, and what each month has spent."""

    def __init__(self, path: str):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS visits (
                id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
                created REAL NOT NULL, expires REAL NOT NULL,
                budget REAL NOT NULL, spent REAL NOT NULL DEFAULT 0,
                revoked INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS months (month TEXT PRIMARY KEY, spent REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS requests (
                at REAL NOT NULL, visit TEXT NOT NULL, path TEXT NOT NULL,
                model TEXT NOT NULL, status INTEGER, cost REAL NOT NULL, usage TEXT);
        """)

    @staticmethod
    def hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def month_spent(self, month: str) -> float:
        row = self.db.execute("SELECT spent FROM months WHERE month=?", (month,)).fetchone()
        return row[0] if row else 0.0

    def new_visit(self, budget: float, minutes: float, note: str, now: float) -> tuple[dict, str]:
        token = "adv-" + secrets.token_urlsafe(32)
        vid = secrets.token_hex(8)
        self.db.execute("INSERT INTO visits (id, token_hash, created, expires, budget, note) VALUES (?,?,?,?,?,?)",
                        (vid, self.hash(token), now, now + minutes * 60, budget, note))
        return self.visit(vid), token

    def _row(self, row) -> dict | None:
        if not row:
            return None
        keys = ("id", "created", "expires", "budget", "spent", "revoked", "note")
        return dict(zip(keys, row))

    def visit(self, vid: str) -> dict | None:
        return self._row(self.db.execute(
            "SELECT id, created, expires, budget, spent, revoked, note FROM visits WHERE id=?", (vid,)).fetchone())

    def visit_by_token(self, token: str) -> dict | None:
        return self._row(self.db.execute(
            "SELECT id, created, expires, budget, spent, revoked, note FROM visits WHERE token_hash=?",
            (self.hash(token),)).fetchone())

    def revoke(self, vid: str) -> bool:
        return self.db.execute("UPDATE visits SET revoked=1 WHERE id=?", (vid,)).rowcount > 0

    def active_visits(self, now: float) -> int:
        return self.db.execute("SELECT count(*) FROM visits WHERE revoked=0 AND expires>?", (now,)).fetchone()[0]

    def charge(self, vid: str, month: str, path: str, model: str, status, dollars: float, usage, now: float):
        with self.db:
            self.db.execute("BEGIN")
            self.db.execute("UPDATE visits SET spent=spent+? WHERE id=?", (dollars, vid))
            self.db.execute("INSERT INTO months (month, spent) VALUES (?, ?) "
                            "ON CONFLICT(month) DO UPDATE SET spent=spent+excluded.spent", (month, dollars))
            self.db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?)",
                            (now, vid, path, model, status, dollars, json.dumps(usage) if usage else None))


class Usage:
    """Reads a response's ``usage`` as it passes: a stream's events, or a
    whole JSON body. Takes the raw body, chunked or not."""

    def __init__(self, chunked: bool, stream: bool):
        self.dechunk = Dechunk() if chunked else None
        self.stream = stream
        self.text = b""
        self.usage: dict | None = None
        self.complete = False     # a stream's message_stop, or a parsed JSON body
        self.error = None         # an error response's message, for the log

    def feed(self, raw: bytes):
        data = self.dechunk.feed(raw) if self.dechunk else raw
        if not self.stream:
            if len(self.text) < MAX_BODY:
                self.text += data
            return
        self.text += data.replace(b"\r\n", b"\n")
        while b"\n\n" in self.text:
            event, self.text = self.text.split(b"\n\n", 1)
            for line in event.split(b"\n"):
                if line.startswith(b"data:"):
                    self._event(line[5:].strip())

    def _event(self, data: bytes):
        try:
            ev = json.loads(data)
        except ValueError:
            return
        kind = ev.get("type")
        if kind == "message_start":
            self.usage = dict((ev.get("message") or {}).get("usage") or {})
        elif kind == "message_delta" and isinstance(ev.get("usage"), dict):
            self.usage = {**(self.usage or {}), **{k: v for k, v in ev["usage"].items() if v is not None}}
        elif kind == "message_stop":
            self.complete = True

    def finish(self):
        if not self.stream:
            try:
                body = json.loads(self.text)
                if isinstance(body, dict) and isinstance(body.get("usage"), dict):
                    self.usage = body["usage"]
                if isinstance(body, dict) and isinstance(body.get("error"), dict):
                    self.error = str(body["error"].get("message", ""))[:300]
                self.complete = True
            except ValueError:
                pass

    @property
    def body_done(self) -> bool:
        return bool(self.dechunk and self.dechunk.done)


class Dechunk:
    """Undoes chunked transfer encoding a piece at a time."""

    def __init__(self):
        self.buf = b""
        self.left = 0
        self.state = "size"
        self.done = False

    def feed(self, data: bytes) -> bytes:
        self.buf += data
        out = bytearray()
        while not self.done:
            if self.state == "size":
                i = self.buf.find(b"\r\n")
                if i < 0:
                    break
                line, self.buf = self.buf[:i], self.buf[i + 2:]
                self.left = int(line.split(b";", 1)[0].strip() or b"0", 16)
                self.state = "data" if self.left else "trailer"
            elif self.state == "data":
                take = self.buf[:self.left]
                out += take
                self.buf = self.buf[len(take):]
                self.left -= len(take)
                if self.left:
                    break
                self.state = "crlf"
            elif self.state == "crlf":
                if len(self.buf) < 2:
                    break
                self.buf = self.buf[2:]
                self.state = "size"
            else:   # trailer: ends at an empty line
                if self.buf.startswith(b"\r\n") or b"\r\n\r\n" in self.buf:
                    self.done = True
                break
        return bytes(out)


async def read_request(reader):
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 60)
    lines = head.decode("latin-1").split("\r\n")
    method, target, version = lines[0].split(" ", 2)
    headers = []
    for line in lines[1:]:
        if line:
            name, _, value = line.partition(":")
            headers.append((name.strip(), value.strip()))
    lower = {n.lower(): v for n, v in headers}
    body = b""
    if "chunked" in lower.get("transfer-encoding", "").lower():
        d = Dechunk()
        out = bytearray()
        while not d.done:
            piece = await asyncio.wait_for(reader.read(65536), 60)
            if not piece:
                raise ValueError("truncated chunked body")
            out += d.feed(piece)
            if len(out) > MAX_BODY:
                raise Refused(413, "request_too_large", "The request is too large.")
        body = bytes(out)
    elif lower.get("content-length"):
        n = int(lower["content-length"])
        if n > MAX_BODY:
            raise Refused(413, "request_too_large", "The request is too large.")
        body = await asyncio.wait_for(reader.readexactly(n), 60)
    return method, target, version, headers, lower, body


def http_response(status: int, obj, reason: str = "") -> bytes:
    body = json.dumps(obj).encode()
    reason = reason or {200: "OK", 201: "Created", 400: "Bad Request", 401: "Unauthorized",
                        403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
                        413: "Payload Too Large", 429: "Too Many Requests", 502: "Bad Gateway",
                        503: "Service Unavailable"}.get(status, "Error")
    return (f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body


def api_error(status: int, kind: str, message: str) -> bytes:
    return http_response(status, {"type": "error", "error": {"type": kind, "message": message}})


class Proxy:
    def __init__(self, *, key: str, admin_token: str, db: str, monthly_cap: float,
                 upstream: str = "https://api.anthropic.com", clock=time.time):
        self.key = key
        self.admin_token = admin_token
        self.store = Store(db)
        self.cap = monthly_cap
        u = urlsplit(upstream)
        self.up_tls = u.scheme == "https"
        self.up_host = u.hostname
        self.up_port = u.port or (443 if self.up_tls else 80)
        self.clock = clock
        self.reserved = 0.0                 # set aside for requests in flight
        self.in_flight: dict[str, int] = {}

    # --- the dispatcher's side

    def _admin(self, lower) -> bool:
        auth = lower.get("authorization", "")
        return auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].encode(), self.admin_token.encode())

    def _visit_view(self, v: dict, now: float) -> dict:
        return {"id": v["id"], "budget": round(v["budget"], 4), "spent": round(v["spent"], 4),
                "remaining": round(max(0.0, v["budget"] - v["spent"]), 4),
                "expires": datetime.fromtimestamp(v["expires"], timezone.utc).isoformat(timespec="seconds"),
                "seconds_left": max(0, int(v["expires"] - now)),
                "active": not v["revoked"] and v["expires"] > now and v["spent"] < v["budget"],
                "note": v["note"]}

    def admin(self, method: str, path: str, body: bytes) -> bytes:
        now = self.clock()
        month = month_of(now)
        if path == "/admin/status" and method == "GET":
            spent = self.store.month_spent(month)
            return http_response(200, {"month": month, "spent": round(spent, 4), "cap": self.cap,
                                       "remaining": round(max(0.0, self.cap - spent), 4),
                                       "reserved": round(self.reserved, 4),
                                       "active_visits": self.store.active_visits(now)})
        if path == "/admin/visits" and method == "POST":
            try:
                req = json.loads(body or b"{}")
                budget = float(req.get("budget", DEFAULT_BUDGET))
                minutes = float(req.get("minutes", DEFAULT_MINUTES))
                note = str(req.get("note", ""))[:200]
            except (ValueError, TypeError, AttributeError):
                return http_response(400, {"error": "expected {\"budget\": dollars, \"minutes\": n}"})
            if not (0 < budget <= MAX_BUDGET and 0 < minutes <= MAX_MINUTES):
                return http_response(400, {"error": f"budget must be in (0, {MAX_BUDGET}], minutes in (0, {MAX_MINUTES}]"})
            if self.store.month_spent(month) + self.reserved + budget > self.cap:
                return http_response(503, {"error": "the demo has reached its spending cap for the month",
                                           "month": month})
            v, token = self.store.new_visit(budget, minutes, note, now)
            log(event="visit", id=v["id"], budget=budget, minutes=minutes)
            return http_response(201, {**self._visit_view(v, now), "token": token})
        if path.startswith("/admin/visits/"):
            vid = path.rsplit("/", 1)[1]
            if method == "GET":
                v = self.store.visit(vid)
                return http_response(200, self._visit_view(v, now)) if v else http_response(404, {"error": "no such visit"})
            if method == "DELETE":
                if self.store.revoke(vid):
                    log(event="revoked", id=vid)
                    return http_response(200, {"revoked": vid})
                return http_response(404, {"error": "no such visit"})
        return http_response(404, {"error": "not found"})

    # --- a visit's side

    def _visit(self, lower, now) -> dict:
        token = lower.get("x-api-key") or ""
        auth = lower.get("authorization", "")
        if not token and auth.startswith("Bearer "):
            token = auth[7:]
        v = self.store.visit_by_token(token.strip()) if token else None
        if not v:
            raise Refused(401, "authentication_error", "This is not a demo visit's key.")
        if v["revoked"] or v["expires"] <= now:
            raise Refused(400, "invalid_request_error", "This demo visit has ended. Reload the page to start another.")
        return v

    async def forward(self, writer, method, target, version, headers, lower, body):
        now = self.clock()
        path = target.split("?", 1)[0]
        v = self._visit(lower, now)
        if path not in API_PATHS or method != "POST":
            raise Refused(404, "not_found_error", "The demo offers only POST /v1/messages and /v1/messages/count_tokens.")
        if v["spent"] >= v["budget"]:
            raise Refused(400, "invalid_request_error",
                          f"This demo visit has used its ${v['budget']:.2f} of Claude. Reload the page to start another.")
        if self.in_flight.get(v["id"], 0) >= PER_VISIT_IN_FLIGHT:
            raise Refused(429, "rate_limit_error", "Too many requests at once for one demo visit.")
        body, model, max_tokens = shape_request(body)
        counting = path.endswith("/count_tokens")
        hold = 0.0 if counting else most_it_could_cost(model, len(body), max_tokens)
        month = month_of(now)
        if self.store.month_spent(month) + self.reserved + hold > self.cap:
            raise Refused(400, "invalid_request_error",
                          "The demo has reached its spending cap for this month. Please come back next month.")

        self.reserved += hold
        self.in_flight[v["id"]] = self.in_flight.get(v["id"], 0) + 1
        status, usage, error, charged, started = None, None, None, 0.0, time.monotonic()
        try:
            status, usage, complete, error = await self._exchange(writer, method, target, version, headers, body,
                                                           stream=not counting)
            if counting:
                pass
            elif usage is not None and (complete or status != 200):
                charged = cost(model, usage)
            elif status == 200:
                charged = hold        # a broken response: count the most it could have cost
            # else: an API error, with nothing generated
        finally:
            self.reserved -= hold
            self.in_flight[v["id"]] -= 1
            if not self.in_flight[v["id"]]:
                del self.in_flight[v["id"]]
            if charged or not counting:
                self.store.charge(v["id"], month_of(self.clock()), path, model, status, charged, usage, self.clock())
            log(visit=v["id"], path=path, model=model, status=status, cost=round(charged, 5),
                **({"error": error} if error else {}),
                seconds=round(time.monotonic() - started, 2),
                **({k: usage.get(k) for k in ("input_tokens", "output_tokens",
                                              "cache_read_input_tokens", "cache_creation_input_tokens")}
                   if usage else {}))

    async def _open_upstream(self):
        if self.up_tls:
            ctx = ssl.create_default_context()
            return await asyncio.open_connection(self.up_host, self.up_port, ssl=ctx, server_hostname=self.up_host,
                                                 limit=MAX_HEAD)
        return await asyncio.open_connection(self.up_host, self.up_port, limit=MAX_HEAD)

    async def _exchange(self, writer, method, target, version, headers, body, stream):
        """Sends the request upstream and the response back, byte for byte
        but for a few headers, reading its usage on the way. If the visitor
        goes away, the response is still read to its end, for its usage."""
        try:
            up_r, up_w = await asyncio.wait_for(self._open_upstream(), 30)
        except (OSError, asyncio.TimeoutError) as e:
            raise Refused(502, "api_error", f"The demo's proxy could not reach the API: {e}")
        try:
            kept = [(n, val) for n, val in headers if n.lower() not in REQUEST_DROP]
            kept += [("Host", self.up_host), ("x-api-key", self.key), ("content-length", str(len(body))),
                     ("accept-encoding", "identity"), ("connection", "close")]
            head = f"{method} {target} HTTP/1.1\r\n" + "".join(f"{n}: {val}\r\n" for n, val in kept) + "\r\n"
            up_w.write(head.encode("latin-1") + body)
            await up_w.drain()
            try:
                first = await asyncio.wait_for(up_r.readuntil(b"\r\n\r\n"), READ_TIMEOUT)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError):
                raise Refused(502, "api_error", "The API closed without a response.")
            lines = first.decode("latin-1").split("\r\n")
            status_line, resp_headers = lines[0], [line for line in lines[1:] if line]
            parts = status_line.split(" ", 2)
            status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
            rlower = {}
            out_head = [status_line]
            for line in resp_headers:
                name, _, value = line.partition(":")
                rlower[name.strip().lower()] = value.strip()
                if name.strip().lower() not in RESPONSE_DROP:
                    out_head.append(line)
            out_head.append("Connection: close")
            chunked = "chunked" in rlower.get("transfer-encoding", "").lower()
            length = None if chunked else (int(rlower["content-length"]) if rlower.get("content-length", "").isdigit() else None)
            is_stream = "text/event-stream" in rlower.get("content-type", "")
            reading = Usage(chunked, stream and is_stream)
            client_gone = False

            async def send(data: bytes):
                nonlocal client_gone
                if client_gone:
                    return
                try:
                    writer.write(data)
                    await writer.drain()
                except (ConnectionError, OSError):
                    client_gone = True

            await send(("\r\n".join(out_head) + "\r\n\r\n").encode("latin-1"))
            remaining = length
            while remaining is None or remaining > 0:
                try:
                    piece = await asyncio.wait_for(
                        up_r.read(65536 if remaining is None else min(65536, remaining)), READ_TIMEOUT)
                except (asyncio.TimeoutError, ConnectionError, OSError):
                    break
                if not piece:
                    break
                reading.feed(piece)
                await send(piece)
                if remaining is not None:
                    remaining -= len(piece)
                if reading.body_done:
                    break
            reading.finish()
            if client_gone:
                log(event="visitor-left", status=status, read_to_end=reading.complete)
            return status, reading.usage, reading.complete, reading.error
        finally:
            up_w.close()

    # --- the server

    async def handle(self, reader, writer):
        try:
            try:
                method, target, version, headers, lower, body = await read_request(reader)
                path = target.split("?", 1)[0]
                if path == "/health":
                    writer.write(http_response(200, {"ok": True}))
                elif path.startswith("/admin/"):
                    writer.write(self.admin(method, path, body) if self._admin(lower)
                                 else http_response(401, {"error": "admin token required"}))
                elif path == "/visit" and method == "GET":
                    now = self.clock()
                    writer.write(http_response(200, self._visit_view(self._visit(lower, now), now)))
                else:
                    await self.forward(writer, method, target, version, headers, lower, body)
            except Refused as e:
                writer.write(api_error(e.status, e.kind, e.message))
            await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ConnectionError, ValueError) as e:
            log(error=f"{type(e).__name__}: {e}")
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def serve(self, host: str | None, port: int):
        server = await asyncio.start_server(self.handle, host, port, limit=MAX_HEAD)
        log(listening=f"{host or '*'}:{port}", upstream=f"{self.up_host}:{self.up_port}", cap=self.cap,
            month_spent=round(self.store.month_spent(month_of(self.clock())), 4))
        # As a container's first process, nothing ends it on SIGTERM unless asked.
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        async with server:
            await stop.wait()
        log(event="stopped")


def main(argv=None):
    p = argparse.ArgumentParser(prog="keyproxy", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", default=None, help="default: every address, IPv4 and IPv6")
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    p.add_argument("--db", default=os.environ.get("KEYPROXY_DB", "/data/keyproxy.sqlite"))
    p.add_argument("--monthly-cap", type=float, default=float(os.environ.get("KEYPROXY_MONTHLY_CAP", "50")))
    p.add_argument("--upstream", default=os.environ.get("KEYPROXY_UPSTREAM", "https://api.anthropic.com"))
    a = p.parse_args(argv)
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    admin = os.environ.get("KEYPROXY_ADMIN_TOKEN", "")
    if not key or not admin:
        p.error("set ANTHROPIC_API_KEY and KEYPROXY_ADMIN_TOKEN")
    proxy = Proxy(key=key, admin_token=admin, db=a.db, monthly_cap=a.monthly_cap, upstream=a.upstream)
    try:
        asyncio.run(proxy.serve(a.host, a.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
