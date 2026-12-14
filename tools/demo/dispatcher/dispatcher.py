"""The web demo's front door: lends each visitor a sprite of their own.

A pool of sprites, each made ready by tools/demo/sprite/prepare.sh (a
checkpoint commented "ready", from which a visit starts). When someone
starts the demo, this:

1. takes a ready sprite from the pool;
2. asks the key proxy (tools/demo/keyproxy) for a visit: a token with a
   budget and an end;
3. writes the visit's file into the sprite (``/srv/visit.json``), which its
   ``demo`` service waits for, and sends the visitor to the sprite's URL
   with the link's own token.

A visit ends at its end (30 minutes by default), or sooner when its sprite
has had no connection for a while (it goes to sleep ~30 s after the last
one closes: the tab was closed). The sprite is then made ready again:

- the visit's token is revoked at the key proxy;
- the sprite is restored to "ready" (nothing the visitor did is kept), and
  the "pre-restore" checkpoint a restore leaves behind is deleted;
- its network policy, which a restore clears, is set again: the key proxy
  is the only host it can reach;
- ``/srv/front.json`` tells its waiting page where this front door is, for
  a visitor who comes back to it after their visit.

A visitor who comes back while their visit lasts (a cookie) is sent back to
it. Each address gets a few visits a week; one
that never asked Claude anything doesn't count. The pool's size is the most
visits at once; the key proxy's monthly cap is the most spending.

Endpoints (its pages link relatively, so it can be served under a path):

    GET  /                  starts a visit (a page that posts to /start), or back to yours
    POST /start             lends a sprite; 303 to it
    GET  /health
    GET  /admin/status      the pool and the month (Bearer admin token)
    POST /admin/reset/NAME  end a sprite's visit and make it ready now

Configuration, from the environment:

    SPRITES_TOKEN           a Sprites API token for the pool's sprites (required):
                            read, fs, checkpoint, restore, update
    SPRITES_API             default https://api.sprites.dev
    DEMO_POOL               the sprites' names, comma-separated (required)
    KEYPROXY_URL            the key proxy (required)
    KEYPROXY_ADMIN_TOKEN    its admin token (required)
    DISPATCHER_ADMIN_TOKEN  for /admin here (required)
    DEMO_FRONT_URL          this front door's own URL, for the sprites' waiting page
    DEMO_PROXY_TOKEN        shared with a proxy in front (owenhealy.com/adhocdocs/demo/):
                            a request carrying it in X-Demo-Proxy has its visitor's
                            address in X-Demo-Client-IP, and a request to / without it
                            is sent to DEMO_FRONT_URL
    DEMO_MINUTES            a visit's length (default 30)
    DEMO_BUDGET             a visit's dollars (default 2.50)
    DEMO_IDLE_MINUTES       no connection for this long ends a visit (default 5)
    DEMO_VISITS_PER_WEEK    per address (default 10)
    DEMO_ALLOW              more hosts a sprite may reach, comma-separated
    DISPATCHER_DB           default /data/dispatcher.sqlite
    PORT                    default 8080

Standard library only, like the key proxy. Run one machine, always on: it
ends visits on time.
"""

import hashlib
import hmac
import html
import http.server
import json
import os
import secrets
import signal
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

READY = "ready"
COOKIE = "demo_visitor"
TICK_SECONDS = 15
RETRY_BROKEN_SECONDS = 300


def log(**kw):
    print(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **kw}), file=sys.stderr, flush=True)


class Unavailable(Exception):
    """A service this needs answered with an error."""

    def __init__(self, what: str, status: int, detail: str = ""):
        super().__init__(f"{what}: {status} {detail}".strip())
        self.status = status


def why(body: bytes) -> str:
    """An error answer's message, for the log: its "error" alone, never the rest of
    the body (an answer can carry a token)."""
    try:
        e = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return "(not JSON)"
    if isinstance(e, dict):
        e = e.get("message") or e.get("type")
    return str(e or "")[:300]


def ok(status: int) -> bool:
    return 200 <= status < 300


def call(method: str, url: str, *, token: str, body: bytes | None = None,
         ctype: str = "application/json", timeout: float = 60) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Authorization": f"Bearer {token}",
                                          **({"Content-Type": ctype} if body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Sprites:
    """The few calls of the Sprites API this needs (api.sprites.dev/openapi.json)."""

    def __init__(self, token: str, base: str = "https://api.sprites.dev"):
        self.token, self.base = token, base.rstrip("/")

    def _url(self, name: str, path: str = "", query: dict | None = None) -> str:
        u = f"{self.base}/v1/sprites/{urllib.parse.quote(name)}{path}"
        return u + ("?" + urllib.parse.urlencode(query) if query else "")

    def _ok(self, what: str, status: int, body: bytes) -> bytes:
        if not ok(status):
            raise Unavailable(what, status, why(body))
        return body

    def info(self, name: str) -> dict:
        s, b = call("GET", self._url(name), token=self.token)
        d = json.loads(self._ok("sprite info", s, b))
        return d.get("data") or d

    def checkpoints(self, name: str) -> list:
        s, b = call("GET", self._url(name, "/checkpoints"), token=self.token)
        return json.loads(self._ok("checkpoints", s, b)) or []

    def ready_checkpoint(self, name: str) -> str:
        """The newest checkpoint commented "ready" (the list is newest first)."""
        for c in self.checkpoints(name):
            if (c.get("comment") or "").strip() == READY:
                return c["id"]
        raise Unavailable(f"{name} has no checkpoint commented {READY!r}", 404)

    def restore(self, name: str, checkpoint: str):
        """Restores, reading the progress (NDJSON) to its "complete"."""
        s, b = call("POST", self._url(name, f"/checkpoints/{urllib.parse.quote(checkpoint)}/restore"),
                    token=self.token, timeout=300)
        self._ok("restore", s, b)
        done = False
        for line in b.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "error":
                raise Unavailable("restore", s, str(ev.get("error") or ev.get("data") or "")[:300])
            done = done or ev.get("type") == "complete"
        if not done:
            raise Unavailable("restore", s, "no completion")

    def delete_checkpoint(self, name: str, checkpoint: str):
        s, b = call("DELETE", self._url(name, f"/checkpoints/{urllib.parse.quote(checkpoint)}"), token=self.token)
        self._ok("delete checkpoint", s, b)

    def set_policy(self, name: str, hosts: list[str]):
        rules = [{"action": "allow", "domain": h} for h in hosts]
        s, b = call("POST", self._url(name, "/policy/network"), token=self.token,
                    body=json.dumps({"rules": rules}).encode())
        self._ok("network policy", s, b)

    def write(self, name: str, path: str, data: bytes, mode: str = "0600"):
        s, b = call("PUT", self._url(name, "/fs/write", {"path": path, "mode": mode}), token=self.token,
                    body=data, ctype="application/octet-stream")
        self._ok("write", s, b)


class KeyProxy:
    def __init__(self, url: str, admin_token: str):
        self.url, self.token = url.rstrip("/"), admin_token

    def new_visit(self, minutes: float, budget: float, note: str) -> dict:
        s, b = call("POST", f"{self.url}/admin/visits", token=self.token,
                    body=json.dumps({"minutes": minutes, "budget": budget, "note": note}).encode())
        if not ok(s):
            raise Unavailable("key proxy", s, why(b))
        return json.loads(b)

    def spent(self, vid: str) -> float | None:
        """What the visit has spent; None if the key proxy can't say."""
        try:
            s, b = call("GET", f"{self.url}/admin/visits/{urllib.parse.quote(vid)}", token=self.token, timeout=15)
            return float(json.loads(b)["spent"]) if ok(s) else None
        except Exception:
            return None

    def end_visit(self, vid: str):
        s, b = call("DELETE", f"{self.url}/admin/visits/{urllib.parse.quote(vid)}", token=self.token)
        if not ok(s) and s != 404:
            raise Unavailable("key proxy", s, why(b))

    def status(self) -> dict:
        s, b = call("GET", f"{self.url}/admin/status", token=self.token, timeout=15)
        return json.loads(b) if ok(s) else {"error": s}


class Store:
    """The pool and the visits, in SQLite (one connection, behind a lock)."""

    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sprites (
                name TEXT PRIMARY KEY, state TEXT NOT NULL, url TEXT, checkpoint TEXT,
                visit TEXT, web_token TEXT, visitor TEXT, started REAL, expires REAL,
                idle_since REAL, error TEXT, updated REAL);
            CREATE TABLE IF NOT EXISTS visits (
                id TEXT PRIMARY KEY, sprite TEXT, address TEXT, visitor TEXT,
                started REAL, ended REAL, reason TEXT);
            CREATE INDEX IF NOT EXISTS visits_by_address ON visits(address, started);
            CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT);
        """)
        if "used" not in [r[1] for r in self.db.execute("PRAGMA table_info(visits)")]:
            # whether the visit spent anything on Claude: 0 if not, NULL while unknown
            self.db.execute("ALTER TABLE visits ADD COLUMN used INTEGER")

    def salt(self) -> str:
        """The key addresses are hashed with: made once, kept, so counts survive a restart."""
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO config VALUES ('salt', ?)", (secrets.token_hex(16),))
            return self.db.execute("SELECT v FROM config WHERE k = 'salt'").fetchone()[0]

    def sprite(self, name: str) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM sprites WHERE name = ?", (name,)).fetchone()
            return dict(r) if r else None

    def sprites(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM sprites ORDER BY name")]

    def put(self, name: str, now: float, **fields):
        with self.lock:
            if not self.sprite(name):
                self.db.execute("INSERT INTO sprites (name, state, updated) VALUES (?, 'new', ?)", (name, now))
            fields["updated"] = now
            sets = ", ".join(f"{k} = ?" for k in fields)
            self.db.execute(f"UPDATE sprites SET {sets} WHERE name = ?", (*fields.values(), name))

    def take_ready(self, now: float) -> dict | None:
        """A ready sprite, marked as being lent (so no one else gets it)."""
        with self.lock:
            r = self.db.execute("SELECT * FROM sprites WHERE state = 'ready' ORDER BY updated LIMIT 1").fetchone()
            if not r:
                return None
            self.put(r["name"], now, state="lending")
            return dict(r)

    def lent_to(self, visitor: str, now: float) -> dict | None:
        with self.lock:
            r = self.db.execute("SELECT * FROM sprites WHERE state = 'lent' AND visitor = ? AND expires > ?",
                                (visitor, now)).fetchone()
            return dict(r) if r else None

    def starts_since(self, address: str, since: float) -> list[float]:
        """When the address's visits since then started, oldest first: the ones that count,
        which is all but those known to have spent nothing (a visit still going counts)."""
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT started FROM visits WHERE address = ? AND started > ? AND used IS NOT 0 "
                "ORDER BY started",
                (address, since))]

    def visit_started(self, vid: str, sprite: str, address: str, visitor: str, now: float):
        with self.lock:
            self.db.execute("INSERT INTO visits (id, sprite, address, visitor, started) VALUES (?, ?, ?, ?, ?)",
                            (vid, sprite, address, visitor, now))

    def visit_ended(self, vid: str, reason: str, now: float, used: bool | None = None):
        with self.lock:
            self.db.execute("UPDATE visits SET ended = ?, reason = ?, used = ? WHERE id = ? AND ended IS NULL",
                            (now, reason, None if used is None else int(used), vid))


def viewer_up(url: str, timeout: float = 45) -> bool:
    """Waits for the sprite's viewer: it answers a request without the link's token with
    403, where the "getting ready" page answers 503 and a sprite still starting 502. The
    requests also keep the sprite awake while its visit starts."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=10) as r:
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
        except (urllib.error.URLError, OSError):
            status = 0
        if status and status not in (502, 503, 504):
            return True
        time.sleep(0.5)
    return False


class Full(Exception):
    """No sprite is free; ``wait`` is the seconds until the soonest visit ends."""

    def __init__(self, wait: float):
        self.wait = wait


class OverBudget(Exception):
    pass


class TooMany(Exception):
    def __init__(self, wait: float):
        super().__init__(f"the week's visits are used; the next in {wait:.0f} s")
        self.wait = wait


WEEK = 7 * 86400


def in_about(seconds: float) -> str:
    """Roughly how long: "about 3 days", "about 5 hours", "about 20 minutes"."""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        n = round(seconds / size)
        if n >= 2 or unit == "minute":
            n = max(1, n)
            return f"about {n} {unit}{'s' if n != 1 else ''}"


class Dispatcher:
    def __init__(self, *, sprites: Sprites, keyproxy: KeyProxy, store: Store, pool: list[str],
                 front_url: str = "", minutes: float = 30, budget: float = 2.5, idle_minutes: float = 5,
                 per_week: int = 10, allow: list[str] = (), salt: str = "", wait_up=viewer_up):
        self.sprites, self.keyproxy, self.store, self.pool = sprites, keyproxy, store, pool
        self.front_url, self.minutes, self.budget = front_url, minutes, budget
        self.idle, self.per_week = idle_minutes * 60, per_week
        self.allow = [urllib.parse.urlsplit(keyproxy.url).hostname, *[a for a in allow if a]]
        self.salt = salt or secrets.token_hex(16)
        self.wait_up = wait_up
        self.resetting: set[str] = set()
        self.reset_lock = threading.Lock()

    def address_key(self, address: str) -> str:
        """An address is kept only as a keyed hash: enough to count its visits."""
        return hmac.new(self.salt.encode(), address.encode(), hashlib.sha256).hexdigest()[:24]

    # -- visits ----------------------------------------------------------------------------

    def current(self, visitor: str | None, now: float) -> dict | None:
        return self.store.lent_to(visitor, now) if visitor else None

    def start(self, address: str, visitor: str, now: float) -> dict:
        """Lends a sprite: returns its row, with the visitor's link in ``link``."""
        mine = self.current(visitor, now)
        if mine:
            return {**mine, "link": self.link(mine)}
        key = self.address_key(address)
        if self.per_week:
            starts = self.store.starts_since(key, now - WEEK)
            if len(starts) >= self.per_week:
                # when the visit that makes it one too many is a week old
                raise TooMany(starts[len(starts) - self.per_week] + WEEK - now)
        s = self.store.take_ready(now)
        if not s:
            lent = [x["expires"] for x in self.store.sprites() if x["state"] == "lent" and x["expires"]]
            raise Full(max(0.0, min(lent) - now) if lent else 0.0)
        name = s["name"]
        try:
            try:
                v = self.keyproxy.new_visit(self.minutes, self.budget, name)
            except Unavailable as e:
                if e.status == 503:
                    raise OverBudget() from e
                raise
            # again, whatever happened since its reset (a restore by hand clears it)
            self.sprites.set_policy(name, self.allow)
            web = secrets.token_urlsafe(24)
            visit = {"token": v["token"], "proxy": self.keyproxy.url, "web_token": web,
                     "minutes": self.minutes, "budget": self.budget, "visit": v["id"]}
            try:
                self.sprites.write(name, "/srv/visit.json", json.dumps(visit).encode())
            except Exception:
                self.keyproxy.end_visit(v["id"])
                raise
        except Exception:
            self.store.put(name, now, state="ready")
            raise
        self.store.put(name, now, state="lent", visit=v["id"], web_token=web, visitor=visitor,
                       started=now, expires=now + self.minutes * 60, idle_since=None, error=None)
        self.store.visit_started(v["id"], name, key, visitor, now)
        t = time.time()
        up = self.wait_up(s["url"])
        log(event="lent", sprite=name, visit=v["id"], up=up, seconds=round(time.time() - t, 1))
        s = self.store.sprite(name)
        return {**s, "link": self.link(s)}

    def link(self, s: dict) -> str:
        return f"{s['url'].rstrip('/')}/?token={s['web_token']}"

    # -- making sprites ready --------------------------------------------------------------

    def reset(self, name: str, reason: str, now: float | None = None) -> bool:
        """Ends the sprite's visit, if any, and makes it ready. False if it failed (it's
        left "broken", to be tried again)."""
        with self.reset_lock:
            if name in self.resetting:
                return False
            self.resetting.add(name)
        try:
            s = self.store.sprite(name) or {}
            self.store.put(name, now or time.time(), state="resetting")
            if s.get("visit"):
                spent = self.keyproxy.spent(s["visit"])
                self.keyproxy.end_visit(s["visit"])
                self.store.visit_ended(s["visit"], reason, now or time.time(),
                                       used=None if spent is None else spent > 0)
            info = self.sprites.info(name)
            checkpoint = self.sprites.ready_checkpoint(name)
            self.sprites.restore(name, checkpoint)
            for c in self.sprites.checkpoints(name):
                if (c.get("comment") or "").startswith("pre-restore"):
                    try:
                        self.sprites.delete_checkpoint(name, c["id"])
                    except Unavailable as e:
                        log(event="note", sprite=name, error=str(e))
            self.sprites.set_policy(name, self.allow)
            if self.front_url:
                self.sprites.write(name, "/srv/front.json", json.dumps({"url": self.front_url}).encode(), "0644")
            self.store.put(name, now or time.time(), state="ready", url=info.get("url"), checkpoint=checkpoint,
                           visit=None, web_token=None, visitor=None, started=None, expires=None,
                           idle_since=None, error=None)
            log(event="ready", sprite=name, checkpoint=checkpoint, after=reason)
            return True
        except Exception as e:
            self.store.put(name, now or time.time(), state="broken", error=str(e)[:500])
            log(event="broken", sprite=name, error=str(e)[:500])
            return False
        finally:
            with self.reset_lock:
                self.resetting.discard(name)

    def startup(self):
        """The pool as configured: new sprites are made ready, a sprite caught halfway is
        made ready again, a ready one has its network policy set again; visits go on."""
        now = time.time()
        for name in self.pool:
            s = self.store.sprite(name)
            if not s or s["state"] in ("new", "lending", "resetting", "broken"):
                self.reset(name, "startup", now)
            elif s["state"] == "ready":
                try:
                    self.sprites.set_policy(name, self.allow)
                except Exception as e:
                    log(event="note", sprite=name, error=str(e))
        for s in self.store.sprites():
            if s["name"] not in self.pool and s["state"] != "removed":
                if s["visit"]:
                    try:
                        self.keyproxy.end_visit(s["visit"])
                    except Exception:
                        pass
                self.store.put(s["name"], now, state="removed")

    def tick(self, now: float):
        """Ends visits that are over, and tries broken sprites again."""
        for s in self.store.sprites():
            name = s["name"]
            if name not in self.pool:
                continue
            if s["state"] == "lent":
                if now >= (s["expires"] or 0):
                    self.reset(name, "time", now)
                    continue
                try:
                    status = self.sprites.info(name).get("status")
                except Exception as e:
                    log(event="note", sprite=name, error=str(e))
                    continue
                if status == "running":
                    if s["idle_since"]:
                        self.store.put(name, now, idle_since=None)
                elif not s["idle_since"]:
                    self.store.put(name, now, idle_since=now)
                elif now - s["idle_since"] >= self.idle:
                    self.reset(name, "idle", now)
            elif s["state"] == "broken" and now - (s["updated"] or 0) >= RETRY_BROKEN_SECONDS:
                self.reset(name, "retry", now)

    def run_ticks(self, stop: threading.Event):
        while not stop.wait(TICK_SECONDS):
            try:
                self.tick(time.time())
            except Exception as e:
                log(event="tick", error=str(e))

    def status(self, now: float) -> dict:
        pool = []
        for s in self.store.sprites():
            if s["state"] == "removed":
                continue
            pool.append({"name": s["name"], "state": s["state"], "url": s["url"], "checkpoint": s["checkpoint"],
                         "visit": s["visit"], "minutes_left": round((s["expires"] - now) / 60, 1) if s["expires"] else None,
                         "idle_for": round(now - s["idle_since"]) if s["idle_since"] else None, "error": s["error"]})
        return {"pool": pool, "month": self.keyproxy.status()}


# -- pages ---------------------------------------------------------------------------------

STYLE = """<style>
body{font:17px/1.5 system-ui,sans-serif;max-width:40em;margin:3em auto;padding:0 1em;color:#222;background:#fafaf7}
h1{font-size:1.6em;margin-bottom:.2em} .sub{color:#555;margin-top:0}
button{font:inherit;padding:.55em 1.3em;border-radius:6px;border:1px solid #1d4ed8;background:#2563eb;color:#fff;cursor:pointer}
button:hover{background:#1d4ed8} .note{color:#555;font-size:.92em} a{color:#1d4ed8}
ul{padding-left:1.2em} li{margin:.25em 0}
</style>"""


def page(title: str, body: str) -> bytes:
    return (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title>{STYLE}<body>{body}</body>").encode()


def starting_page() -> bytes:
    """No front page: this posts to /start at once (a GET doesn't start a visit, so a
    link preview or a crawler doesn't take a machine)."""
    return page("adhocdocs demo", """
<form method=post action=start><p>Starting the demo&hellip;</p>
<noscript><p><button>Start the demo</button></p></noscript></form>
<script>document.forms[0].submit()</script>""")


def busy_page(wait: float) -> bytes:
    mins = max(1, round(wait / 60)) if wait else None
    when = f"The next one is free in about {mins} minute{'s' if mins != 1 else ''}." if mins else ""
    return page("adhocdocs demo: busy", f"""<h1>All the demo machines are in use</h1>
<p>{when} Try again then.</p><p><a href=./>Try again</a></p>""")


def message_page(title: str, text: str, again: bool = True) -> bytes:
    link = "<p><a href=./>Try again</a></p>" if again else ""
    return page(f"adhocdocs demo: {title}", f"<h1>{html.escape(title)}</h1><p>{text}</p>{link}")


def make_handler(d: Dispatcher, admin_token: str, proxy_token: str = ""):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "adhocdocs-demo"

        def log_message(self, *a):
            pass

        def send(self, status: int, body: bytes, ctype="text/html; charset=utf-8", headers=()):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def json(self, status: int, obj):
            self.send(status, json.dumps(obj, indent=1).encode(), "application/json")

        def visitor(self) -> str | None:
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE and v:
                    return v
            return None

        def proxied(self) -> bool:
            given = self.headers.get("X-Demo-Proxy", "")
            return bool(proxy_token) and hmac.compare_digest(given, proxy_token)

        def address(self) -> str:
            if self.proxied() and self.headers.get("X-Demo-Client-IP"):
                return self.headers["X-Demo-Client-IP"].strip()
            return (self.headers.get("Fly-Client-IP") or self.client_address[0]).strip()

        def admin(self) -> bool:
            given = self.headers.get("Authorization", "")
            return bool(admin_token) and hmac.compare_digest(given, f"Bearer {admin_token}")

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            now = time.time()
            if path == "/health":
                return self.json(200, {"ok": True})
            if path == "/admin/status":
                return self.json(200, d.status(now)) if self.admin() else self.json(401, {"error": "admin only"})
            if path in ("/", "/index.html"):
                if proxy_token and d.front_url and not self.proxied():
                    return self.send(302, b"", headers=[("Location", d.front_url)])
                mine = d.current(self.visitor(), now)
                if mine:
                    return self.send(302, b"", headers=[("Location", d.link(mine))])
                return self.send(200, starting_page())
            self.send(404, message_page("Not here", "There's nothing at this address.", again=False))

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            now = time.time()
            if int(self.headers.get("Content-Length") or 0):
                self.rfile.read(int(self.headers["Content-Length"]))
            if path.startswith("/admin/reset/"):
                if not self.admin():
                    return self.json(401, {"error": "admin only"})
                name = path.rsplit("/", 1)[1]
                if name not in d.pool:
                    return self.json(404, {"error": "not in the pool"})
                return self.json(200, {"ready": d.reset(name, "admin", now)})
            if path != "/start":
                return self.send(404, message_page("Not here", "There's nothing at this address.", again=False))
            # a form on this page only (another site's page can't start visits with your cookie)
            origin = self.headers.get("Origin")
            host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or ""
            if origin and urllib.parse.urlsplit(origin).netloc != host:
                return self.send(403, message_page("Not from here", "Start the demo from its own page.", again=False))
            visitor = self.visitor() or secrets.token_urlsafe(18)
            # no Path: the cookie belongs to the directory this page is served from
            cookie = (COOKIE, f"{visitor}; Max-Age=86400; HttpOnly; Secure; SameSite=Lax")
            try:
                s = d.start(self.address(), visitor, now)
            except Full as e:
                return self.send(503, busy_page(e.wait), headers=[("Retry-After", str(int(e.wait) or 60))])
            except OverBudget:
                return self.send(503, message_page("The demo is resting",
                                 "It has used this month's allowance of Claude. It will be back next month.",
                                 again=False))
            except TooMany as e:
                return self.send(429, message_page("That's all for this week",
                                 f"Each visitor gets {d.per_week} visits a week (a visit counts once you've "
                                 f"asked Claude something). You can start another in {in_about(e.wait)}.",
                                 again=False),
                                 headers=[("Retry-After", str(int(e.wait)))])
            except Exception as e:
                log(event="start failed", error=str(e)[:500])
                return self.send(503, message_page("Something went wrong",
                                 "The demo couldn't start a machine just now. Try again in a minute."))
            self.send(303, b"", headers=[("Location", s["link"]), ("Set-Cookie", "=".join(cookie))])

    return Handler


class Server(http.server.ThreadingHTTPServer):
    """On every address, IPv6 and IPv4."""
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def main(argv=None):
    env = os.environ
    need = [k for k in ("SPRITES_TOKEN", "DEMO_POOL", "KEYPROXY_URL", "KEYPROXY_ADMIN_TOKEN",
                        "DISPATCHER_ADMIN_TOKEN") if not env.get(k)]
    if need:
        sys.exit(f"dispatcher: set {', '.join(need)}")
    store = Store(env.get("DISPATCHER_DB", "/data/dispatcher.sqlite"))
    d = Dispatcher(
        sprites=Sprites(env["SPRITES_TOKEN"], env.get("SPRITES_API", "https://api.sprites.dev")),
        keyproxy=KeyProxy(env["KEYPROXY_URL"], env["KEYPROXY_ADMIN_TOKEN"]),
        store=store, pool=[p.strip() for p in env["DEMO_POOL"].split(",") if p.strip()],
        front_url=env.get("DEMO_FRONT_URL", ""), minutes=float(env.get("DEMO_MINUTES", 30)),
        budget=float(env.get("DEMO_BUDGET", 2.5)), idle_minutes=float(env.get("DEMO_IDLE_MINUTES", 5)),
        per_week=int(env.get("DEMO_VISITS_PER_WEEK", 10)),
        allow=[a.strip() for a in env.get("DEMO_ALLOW", "").split(",")], salt=store.salt())
    port = int(env.get("PORT", 8080))
    server = Server(("::", port), make_handler(d, env["DISPATCHER_ADMIN_TOKEN"], env.get("DEMO_PROXY_TOKEN", "")))
    server.daemon_threads = True
    stop = threading.Event()

    def bye(*_):
        stop.set()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)
    log(listening=port, pool=d.pool, allow=d.allow)
    threading.Thread(target=lambda: (d.startup(), d.run_ticks(stop)), daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
