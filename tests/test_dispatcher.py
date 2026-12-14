"""The web demo's dispatcher (tools/demo/dispatcher): lending pool sprites,
ending visits and making the sprites ready again. Against one stand-in for
both the Sprites API and the key proxy."""

import http.client
import http.server
import importlib.util
import json
import threading
import urllib.parse
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "dispatcher", Path(__file__).parent.parent / "tools" / "demo" / "dispatcher" / "dispatcher.py")
dp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dp)

TOKEN, ADMIN = "sprites-token", "keyproxy-admin"


class Fake:
    """The Sprites API (/v1/sprites/…) and the key proxy (/admin/…) in one."""

    def __init__(self, names):
        self.sprites = {n: {"status": "cold", "files": {}, "policy": [], "restores": 0,
                            "checkpoints": [{"id": "v3", "comment": "pre-restore 2026-…"},
                                            {"id": "v2", "comment": "ready"}, {"id": "v1", "comment": "initial"}]}
                        for n in names}
        self.visits, self.calls = {}, []
        self.month_full = False
        self.fail_restore = False
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def reply(self, status, obj=None, raw=None):
                body = raw if raw is not None else (json.dumps(obj).encode() if obj is not None else b"")
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def handle_any(self, method):
                u = urllib.parse.urlsplit(self.path)
                q = urllib.parse.parse_qs(u.query)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                auth = self.headers.get("Authorization")
                fake.calls.append((method, u.path))
                parts = u.path.strip("/").split("/")
                if parts[:2] == ["v1", "sprites"]:
                    if auth != f"Bearer {TOKEN}":
                        return self.reply(401, {"error": "token"})
                    s = fake.sprites.get(parts[2])
                    if s is None:
                        return self.reply(404, {"error": "no sprite"})
                    rest = parts[3:]
                    name = parts[2]
                    if method == "GET" and not rest:
                        d = {"name": name, "status": s["status"], "url": f"https://{name}-x.sprites.app"}
                        return self.reply(200, {"data": d, **d})
                    if method == "GET" and rest == ["checkpoints"]:
                        return self.reply(200, s["checkpoints"])
                    if method == "POST" and rest[0] == "checkpoints" and rest[2:] == ["restore"]:
                        if fake.fail_restore:
                            return self.reply(200, raw=b'{"type":"info"}\n{"type":"error","error":"boom"}\n')
                        s["restores"] += 1
                        s["files"] = {}            # the overlay goes back to the checkpoint's
                        s["policy"] = []           # and a restore clears the policy
                        s["checkpoints"].insert(0, {"id": f"v{9 + s['restores']}", "comment": "pre-restore …"})
                        return self.reply(200, raw=b'{"type":"info","data":"Restoring"}\n{"type":"complete"}\n')
                    if method == "DELETE" and rest[0] == "checkpoints":
                        s["checkpoints"] = [c for c in s["checkpoints"] if c["id"] != rest[1]]
                        return self.reply(204)
                    if method == "POST" and rest == ["policy", "network"]:
                        s["policy"] = json.loads(body)["rules"]
                        return self.reply(204)
                    if method == "PUT" and rest == ["fs", "write"]:
                        s["files"][q["path"][0]] = (body, q["mode"][0])
                        return self.reply(200, {"path": q["path"][0], "size": len(body), "mode": q["mode"][0]})
                    return self.reply(404, {"error": "no route"})
                if parts[0] == "admin":
                    if auth != f"Bearer {ADMIN}":
                        return self.reply(401, {"error": "admin"})
                    if method == "POST" and parts[1:] == ["visits"]:
                        if fake.month_full:
                            return self.reply(503, {"error": "the month's cap"})
                        vid = f"visit{len(fake.visits) + 1}"
                        fake.visits[vid] = {"active": True, "spent": 0.0, **json.loads(body)}
                        return self.reply(201, {"id": vid, "token": f"tok-{vid}"})     # as the key proxy does
                    if method == "GET" and parts[1] == "visits" and len(parts) == 3:
                        v = fake.visits.get(parts[2])
                        return self.reply(200, {"id": parts[2], **v}) if v else self.reply(404, {"error": "no such visit"})
                    if method == "DELETE" and parts[1] == "visits":
                        v = fake.visits.get(parts[2])
                        if not v:
                            return self.reply(404, {"error": "no such visit"})
                        v["active"] = False
                        return self.reply(200, {"revoked": parts[2]})
                    if method == "GET" and parts[1:] == ["status"]:
                        return self.reply(200, {"spent": 0.1, "cap": 50})
                return self.reply(404, {"error": "no route"})

            def do_GET(self):
                self.handle_any("GET")

            def do_POST(self):
                self.handle_any("POST")

            def do_PUT(self):
                self.handle_any("PUT")

            def do_DELETE(self):
                self.handle_any("DELETE")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def rig():
    fake = Fake(["demo-1", "demo-2"])
    d = dp.Dispatcher(sprites=dp.Sprites(TOKEN, fake.url), keyproxy=dp.KeyProxy(fake.url, ADMIN),
                      store=dp.Store(":memory:"), pool=["demo-1", "demo-2"], front_url="https://front.example",
                      minutes=30, budget=2.5, idle_minutes=5, per_week=10, wait_up=lambda url: True)
    d.startup()
    yield fake, d
    fake.server.shutdown()


def test_startup_makes_the_pool_ready(rig):
    fake, d = rig
    for name in ("demo-1", "demo-2"):
        s, f = d.store.sprite(name), fake.sprites[name]
        assert s["state"] == "ready" and s["checkpoint"] == "v2" and s["url"] == f"https://{name}-x.sprites.app"
        assert f["restores"] == 1
        # only the key proxy, which a restore had cleared
        assert f["policy"] == [{"action": "allow", "domain": "127.0.0.1"}]
        # the restore's own leftover checkpoints are gone; "ready" and the rest stay
        assert [c["id"] for c in f["checkpoints"]] == ["v2", "v1"]
        assert json.loads(f["files"]["/srv/front.json"][0]) == {"url": "https://front.example"}


def test_a_visit_is_lent_a_sprite_and_its_file(rig):
    fake, d = rig
    for f in fake.sprites.values():
        f["policy"] = []                         # cleared since (a restore by hand)
    s = d.start("1.2.3.4", "alice", 1000.0)
    assert s["state"] == "lent" and s["expires"] == 1000.0 + 30 * 60
    assert fake.sprites[s["name"]]["policy"] == [{"action": "allow", "domain": "127.0.0.1"}]
    body, mode = fake.sprites[s["name"]]["files"]["/srv/visit.json"]
    visit = json.loads(body)
    assert mode == "0600"
    assert visit == {"token": "tok-visit1", "proxy": fake.url, "web_token": s["web_token"],
                     "minutes": 30, "budget": 2.5, "visit": "visit1"}
    assert s["link"] == f"https://{s['name']}-x.sprites.app/?token={s['web_token']}"
    assert fake.visits["visit1"]["note"] == s["name"]
    # coming back: the same visit, not another
    again = d.start("1.2.3.4", "alice", 1100.0)
    assert (again["name"], again["visit"]) == (s["name"], s["visit"]) and len(fake.visits) == 1


def test_a_full_pool_says_when_the_next_is_free(rig):
    fake, d = rig
    d.start("1.1.1.1", "a", 1000.0)
    d.start("2.2.2.2", "b", 1060.0)
    with pytest.raises(dp.Full) as e:
        d.start("3.3.3.3", "c", 1200.0)
    assert e.value.wait == 1000.0 + 1800 - 1200.0
    assert len(fake.visits) == 2


def test_the_months_cap_and_an_addresss_week(rig):
    fake, d = rig
    fake.month_full = True
    with pytest.raises(dp.OverBudget):
        d.start("1.1.1.1", "a", 1000.0)
    assert all(s["state"] == "ready" for s in d.store.sprites())   # the sprite went back
    fake.month_full = False
    d.per_week = 2
    d.start("1.1.1.1", "a", 1000.0)
    d.start("1.1.1.1", "b", 1000.0 + 86400)  # a day later
    with pytest.raises(dp.TooMany) as e:
        d.start("1.1.1.1", "c", 1000.0 + 2 * 86400)
    assert e.value.wait == 5 * 86400  # the first visit is a week old in five days
    assert dp.in_about(e.value.wait) == "about 5 days" and dp.in_about(7200) == "about 2 hours"
    assert dp.in_about(30) == "about 1 minute"
    d.tick(1000.0 + dp.WEEK)  # their visits ended long ago
    d.start("1.1.1.1", "c", 1000.0 + dp.WEEK)  # a week after the first


def test_a_visit_ends_on_time_and_its_sprite_is_ready_again(rig):
    fake, d = rig
    s = d.start("1.1.1.1", "a", 1000.0)
    name = s["name"]
    fake.sprites[name]["status"] = "running"
    d.tick(1000.0 + 600)
    assert d.store.sprite(name)["state"] == "lent"
    d.tick(1000.0 + 1800)
    s2, f = d.store.sprite(name), fake.sprites[name]
    assert s2["state"] == "ready" and s2["visit"] is None and s2["web_token"] is None
    assert fake.visits["visit1"]["active"] is False
    assert f["restores"] == 2 and "/srv/visit.json" not in f["files"]
    assert f["policy"] == [{"action": "allow", "domain": "127.0.0.1"}]
    assert [c["id"] for c in f["checkpoints"]] == ["v2", "v1"]
    row = d.store.db.execute("SELECT reason, ended FROM visits WHERE id = 'visit1'").fetchone()
    assert tuple(row) == ("time", 1000.0 + 1800)
    # the visitor coming back gets the front page, not the old link
    assert d.current("a", 1000.0 + 1801) is None


def test_a_visit_left_idle_ends_early(rig):
    fake, d = rig
    name = d.start("1.1.1.1", "a", 1000.0)["name"]
    fake.sprites[name]["status"] = "running"
    d.tick(1060.0)
    fake.sprites[name]["status"] = "warm"           # the tab was closed: the sprite went to sleep
    d.tick(1120.0)
    assert d.store.sprite(name)["idle_since"] == 1120.0
    fake.sprites[name]["status"] = "running"         # back again
    d.tick(1180.0)
    assert d.store.sprite(name)["idle_since"] is None
    fake.sprites[name]["status"] = "cold"
    d.tick(1240.0)
    d.tick(1240.0 + 299)
    assert d.store.sprite(name)["state"] == "lent"
    d.tick(1240.0 + 300)
    assert d.store.sprite(name)["state"] == "ready"
    assert d.store.db.execute("SELECT reason FROM visits").fetchone()[0] == "idle"


def test_a_failed_restore_leaves_it_broken_and_out_of_the_pool_until_it_works(rig):
    fake, d = rig
    name = d.start("1.1.1.1", "a", 1000.0)["name"]
    fake.sprites[name]["status"] = "running"
    fake.fail_restore = True
    d.tick(1000.0 + 1800)
    s = d.store.sprite(name)
    assert s["state"] == "broken" and "boom" in s["error"]
    assert fake.visits["visit1"]["active"] is False        # its token ended all the same
    d.start("2.2.2.2", "b", 1000.0 + 1801)                  # the other sprite
    with pytest.raises(dp.Full):
        d.start("3.3.3.3", "c", 1000.0 + 1802)
    fake.fail_restore = False
    d.tick(s["updated"] + dp.RETRY_BROKEN_SECONDS - 1)
    assert d.store.sprite(name)["state"] == "broken"
    d.tick(s["updated"] + dp.RETRY_BROKEN_SECONDS)
    assert d.store.sprite(name)["state"] == "ready"


def test_the_front_door_over_http(rig):
    fake, d = rig
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dp.make_handler(d, "front-admin"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    def req(method, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, headers=headers or {})
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode()

    try:
        # no front page: one that posts to /start at once (a GET alone doesn't take a machine)
        status, _, body = req("GET", "/")
        assert status == 200 and "action=start" in body and "submit()" in body
        assert all(s["state"] == "ready" for s in d.store.sprites())
        # from another site's page: refused
        status, _, _ = req("POST", "/start", {"Origin": "https://evil.example", "Host": f"127.0.0.1:{port}"})
        assert status == 403
        status, h, _ = req("POST", "/start", {"Origin": f"http://127.0.0.1:{port}"})
        assert status == 303 and "/?token=" in h["Location"]
        cookie = h["Set-Cookie"].split(";")[0]
        assert cookie.startswith("demo_visitor=") and "HttpOnly" in h["Set-Cookie"]
        # coming back while the visit lasts: straight to it
        status, h2, _ = req("GET", "/", {"Cookie": cookie})
        assert status == 302 and h2["Location"] == h["Location"]
        assert req("GET", "/admin/status")[0] == 401
        status, _, body = req("GET", "/admin/status", {"Authorization": "Bearer front-admin"})
        pool = json.loads(body)["pool"]
        assert status == 200 and sorted(p["state"] for p in pool) == ["lent", "ready"]
        assert "web_token" not in body and "tok-" not in body
    finally:
        server.shutdown()


def test_an_error_is_logged_without_the_rest_of_its_answer():
    assert dp.why(b'{"error": "the month\'s cap", "token": "adv-secret"}') == "the month's cap"
    assert dp.why(b'{"error": {"type": "x", "message": "no"}, "token": "adv-secret"}') == "no"
    assert dp.why(b'{"id": "v1", "token": "adv-secret"}') == ""
    assert dp.why(b"adv-secret") == "(not JSON)"


def test_behind_a_proxy_under_a_path(rig):
    fake, d = rig
    d.front_url = "https://example.com/adhocdocs/demo/"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), dp.make_handler(d, "front-admin", "proxy-secret"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    def req(method, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, headers=headers or {})
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read().decode()

    via = {"X-Demo-Proxy": "proxy-secret", "X-Forwarded-Host": "example.com"}
    try:
        # straight to it: sent to the proxy's address
        status, h, _ = req("GET", "/")
        assert status == 302 and h["Location"] == d.front_url
        # through the proxy: the page, linking relatively
        status, _, body = req("GET", "/", via)
        assert status == 200 and "action=start>" in body and "action=/" not in body
        # the visitor's address is the proxy's word for it, and only the proxy's
        d.per_week = 1
        start = {**via, "Origin": "https://example.com", "X-Demo-Client-IP": "203.0.113.9"}
        status, h, _ = req("POST", "/start", start)
        assert status == 303 and "Path=" not in h["Set-Cookie"]
        assert req("POST", "/start", start)[0] == 429
        assert req("POST", "/start", {**start, "X-Demo-Client-IP": "203.0.113.10"})[0] == 303
        # without the proxy's token the header is ignored: not 429 for 203.0.113.9, but
        # counted as 127.0.0.1, which finds the pool full
        status, _, body = req("POST", "/start", {**start, "X-Demo-Proxy": "wrong"})
        assert status == 503 and "href=./" in body
    finally:
        server.shutdown()


def test_a_visit_that_never_asked_claude_doesnt_count(rig):
    fake, d = rig
    d.per_week = 1
    s = d.start("1.1.1.1", "a", 1000.0)
    with pytest.raises(dp.TooMany):                # one still going counts
        d.start("1.1.1.1", "b", 1001.0)
    d.reset(s["name"], "idle", 1500.0)              # it spent nothing
    s = d.start("1.1.1.1", "b", 1600.0)
    fake.visits[s["visit"]]["spent"] = 0.02
    d.reset(s["name"], "idle", 2000.0)
    with pytest.raises(dp.TooMany):
        d.start("1.1.1.1", "c", 2100.0)
    # when the key proxy can't say, it counts
    d.per_week = 2
    fake.month_full = False
    s = d.start("2.2.2.2", "d", 2200.0)
    fake.visits.pop(s["visit"])
    d.reset(s["name"], "idle", 2300.0)
    d.per_week = 1
    with pytest.raises(dp.TooMany):
        d.start("2.2.2.2", "e", 2400.0)

