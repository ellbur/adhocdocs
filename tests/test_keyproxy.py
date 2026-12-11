"""The web demo's key proxy (tools/demo/keyproxy): visit tokens in place of
the key, Sonnet only, a budget per visit and a cap per month, counted from
the usage the API reports. Run against a stand-in for the API."""

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "keyproxy", Path(__file__).parent.parent / "tools" / "demo" / "keyproxy" / "keyproxy.py")
kp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kp)

KEY = "sk-real-key-for-tests"
ADMIN = "admin-token-for-tests"
USAGE = {"input_tokens": 1000, "cache_read_input_tokens": 20000, "output_tokens": 500,
         "cache_creation_input_tokens": 4000,
         "cache_creation": {"ephemeral_5m_input_tokens": 4000, "ephemeral_1h_input_tokens": 0}}
# 1000*2 + 4000*2*1.25 + 20000*0.10 + 500*10, per million
USAGE_COST = (2000 + 10000 + 2000 + 5000) / 1e6


def sse(usage, model="claude-sonnet-5-5", stop=True):
    start = {"type": "message_start", "message": {"model": model, "usage": {**usage, "output_tokens": 1}}}
    events = [start,
              {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hello"}},
              {"type": "message_delta", "usage": {"output_tokens": usage["output_tokens"]}}]
    if stop:
        events.append({"type": "message_stop"})
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


class FakeAPI:
    """Answers each request with the next of ``replies``, and keeps what it got."""

    def __init__(self):
        self.got = []
        self.replies = []

    async def handle(self, reader, writer):
        method, target, version, headers, lower, body = await kp.read_request(reader)
        self.got.append({"target": target, "headers": lower, "body": json.loads(body) if body else None})
        reply = self.replies.pop(0)
        await reply(writer)
        writer.close()

    @staticmethod
    def stream(usage=USAGE, pause=0.0, stop=True):
        async def reply(w):
            body = sse(usage, stop=stop)
            w.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n"
                    b"anthropic-organization-id: org-secret\r\nrequest-id: req_1\r\n\r\n")
            for i in range(0, len(body), 37):     # chunks that split events and lines
                piece = body[i:i + 37]
                w.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
                await w.drain()
                if pause:
                    await asyncio.sleep(pause)
            w.write(b"0\r\n\r\n")
            await w.drain()
        return reply

    @staticmethod
    def json(status, obj):
        async def reply(w):
            body = json.dumps(obj).encode()
            w.write(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                    .encode() + body)
            await w.drain()
        return reply


async def call(port, method, path, body=None, headers=None, read=True):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    data = json.dumps(body).encode() if body is not None else b""
    head = f"{method} {path} HTTP/1.1\r\nHost: x\r\nContent-Length: {len(data)}\r\n"
    head += "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
    w.write(head.encode() + b"\r\n" + data)
    await w.drain()
    if not read:
        return r, w
    raw = await r.read()
    w.close()
    head, _, rest = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, head.decode(), rest


def dechunked(rest):
    d = kp.Dechunk()
    out = d.feed(rest)
    assert d.done
    return out


def parse(rest):
    return json.loads(rest)


class Rig:
    def __init__(self, tmp_path, cap=50.0):
        self.api = FakeAPI()
        self.tmp_path = tmp_path
        self.cap = cap
        self.now = 1_800_000_000.0         # 2027-01-15

    async def __aenter__(self):
        self.api_server = await asyncio.start_server(self.api.handle, "127.0.0.1", 0)
        api_port = self.api_server.sockets[0].getsockname()[1]
        self.proxy = kp.Proxy(key=KEY, admin_token=ADMIN, db=str(self.tmp_path / "kp.sqlite"),
                              monthly_cap=self.cap, upstream=f"http://127.0.0.1:{api_port}",
                              clock=lambda: self.now)
        self.server = await asyncio.start_server(self.proxy.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *a):
        self.server.close()
        self.api_server.close()

    async def visit(self, **kw):
        status, _, rest = await call(self.port, "POST", "/admin/visits", kw,
                                     {"Authorization": f"Bearer {ADMIN}"})
        assert status == 201, rest
        return parse(rest)

    async def messages(self, token, body=None, path="/v1/messages?beta=true"):
        body = body or {"model": "claude-opus-5-5", "max_tokens": 1000, "stream": True,
                        "messages": [{"role": "user", "content": "hi"}]}
        return await call(self.port, "POST", path, body, {"x-api-key": token})

    async def status(self):
        return parse((await call(self.port, "GET", "/admin/status", None,
                                 {"Authorization": f"Bearer {ADMIN}"}))[2])


def run(coro):
    return asyncio.run(coro)


def test_a_visit_token_stands_in_for_the_key_and_its_cost_is_counted(tmp_path):
    async def go():
        async with Rig(tmp_path) as rig:
            v = await rig.visit()
            rig.api.replies.append(FakeAPI.stream())
            status, head, rest = await rig.messages(v["token"])
            assert status == 200
            assert "org-secret" not in head and "request-id: req_1" in head
            assert dechunked(rest) == sse(USAGE)           # the stream passes through as it came
            sent = rig.api.got[0]
            assert sent["headers"]["x-api-key"] == KEY
            assert v["token"] not in json.dumps(sent["headers"])
            assert sent["target"] == "/v1/messages?beta=true"
            assert sent["body"]["model"] == "claude-sonnet-5-5"     # Opus was asked for
            got = parse((await call(rig.port, "GET", "/visit", None, {"x-api-key": v["token"]}))[2])
            assert got["spent"] == pytest.approx(USAGE_COST, abs=1e-4)
            assert got["remaining"] == pytest.approx(2.5 - USAGE_COST, abs=1e-4)
            s = await rig.status()
            assert s["spent"] == pytest.approx(USAGE_COST, abs=1e-4) and s["month"] == "2027-01"
            assert s["reserved"] == 0 and s["active_visits"] == 1
    run(go())


def test_the_request_is_shaped_haiku_stays_haiku_server_tools_go(tmp_path):
    async def go():
        async with Rig(tmp_path) as rig:
            v = await rig.visit()
            rig.api.replies += [FakeAPI.json(200, {"usage": USAGE, "content": []}),
                                FakeAPI.json(200, {"input_tokens": 12})]
            body = {"model": "claude-haiku-4-5", "max_tokens": 100, "speed": "fast", "service_tier": "auto",
                    "messages": [{"role": "user", "content": "hi"}],
                    "tools": [{"name": "Read", "input_schema": {}},
                              {"type": "web_search_20260318", "name": "web_search"}]}
            status, _, rest = await rig.messages(v["token"], body)
            assert status == 200
            sent = rig.api.got[0]["body"]
            assert sent["model"] == "claude-haiku-5-5"
            assert [t["name"] for t in sent["tools"]] == ["Read"]
            assert "speed" not in sent and "service_tier" not in sent
            # Haiku's rates, from a JSON (not streamed) reply
            assert (await rig.status())["spent"] == pytest.approx(kp.cost("claude-haiku-5-5", USAGE), abs=1e-4)
            status, _, rest = await rig.messages(v["token"], body, "/v1/messages/count_tokens?beta=true")
            assert status == 200 and parse(rest) == {"input_tokens": 12}
            assert (await rig.status())["spent"] == pytest.approx(kp.cost("claude-haiku-5-5", USAGE), abs=1e-4)

            status, _, rest = await rig.messages(v["token"], {**body, "mcp_servers": []})
            assert status == 400 and "mcp_servers" in parse(rest)["error"]["message"]
            assert len(rig.api.got) == 2
    run(go())


def test_what_a_token_cannot_do(tmp_path):
    async def go():
        async with Rig(tmp_path) as rig:
            status, _, rest = await rig.messages("sk-ant-somebody-else")
            assert status == 401 and parse(rest)["error"]["type"] == "authentication_error"
            v = await rig.visit(minutes=30)
            for method, path in [("GET", "/v1/models"), ("POST", "/v1/messages/batches"), ("POST", "/v1/files")]:
                status, _, _ = await call(rig.port, method, path, {}, {"x-api-key": v["token"]})
                assert status == 404
            status, _, _ = await call(rig.port, "GET", "/admin/status", None, {"Authorization": f"Bearer {v['token']}"})
            assert status == 401
            rig.now += 31 * 60
            status, _, rest = await rig.messages(v["token"])
            assert status == 400 and "ended" in parse(rest)["error"]["message"]
            v2 = await rig.visit()
            await call(rig.port, "DELETE", f"/admin/visits/{v2['id']}", None, {"Authorization": f"Bearer {ADMIN}"})
            status, _, _ = await rig.messages(v2["token"])
            assert status == 400
            assert rig.api.got == []
    run(go())


def test_a_visit_stops_at_its_budget(tmp_path):
    async def go():
        async with Rig(tmp_path) as rig:
            v = await rig.visit(budget=0.03)
            rig.api.replies += [FakeAPI.stream(), FakeAPI.stream()]
            assert (await rig.messages(v["token"]))[0] == 200      # 0.019
            assert (await rig.messages(v["token"]))[0] == 200      # 0.038: over, by one request
            status, _, rest = await rig.messages(v["token"])
            assert status == 400 and "$0.03" in parse(rest)["error"]["message"]
            assert len(rig.api.got) == 2
            other = await rig.visit()
            rig.api.replies.append(FakeAPI.stream())
            assert (await rig.messages(other["token"]))[0] == 200
    run(go())


def test_the_month_never_passes_its_cap(tmp_path):
    async def go():
        async with Rig(tmp_path, cap=1.0) as rig:
            v = await rig.visit(budget=0.5)
            big = {"model": "claude-sonnet-5-5", "max_tokens": 128000, "stream": True,
                   "messages": [{"role": "user", "content": "hi"}]}
            # 128000 output tokens could cost $1.28: more than the month has
            status, _, rest = await rig.messages(v["token"], big)
            assert status == 400 and "this month" in parse(rest)["error"]["message"]
            rig.api.replies.append(FakeAPI.stream())
            assert (await rig.messages(v["token"]))[0] == 200
            # a new visit is not given more than the month has left
            status, _, rest = await call(rig.port, "POST", "/admin/visits", {"budget": 1.0},
                                         {"Authorization": f"Bearer {ADMIN}"})
            assert status == 503
            # the next month starts again
            rig.now += 31 * 24 * 3600
            assert (await rig.status())["spent"] == 0
            assert (await rig.visit(budget=1.0))["budget"] == 1.0
    run(go())


def test_spending_outlasts_a_restart(tmp_path):
    async def go():
        async with Rig(tmp_path) as rig:
            v = await rig.visit()
            rig.api.replies.append(FakeAPI.stream())
            await rig.messages(v["token"])
        async with Rig(tmp_path) as rig:
            assert (await rig.status())["spent"] == pytest.approx(USAGE_COST, abs=1e-4)
            got = parse((await call(rig.port, "GET", "/visit", None, {"x-api-key": v["token"]}))[2])
            assert got["spent"] == pytest.approx(USAGE_COST, abs=1e-4)
    run(go())


def test_a_visitor_who_hangs_up_is_still_charged_what_it_cost(tmp_path):
    async def go():
        async with Rig(tmp_path) as rig:
            v = await rig.visit()
            rig.api.replies.append(FakeAPI.stream(pause=0.02))
            r, w = await call(rig.port, "POST", "/v1/messages", {"model": "x", "max_tokens": 10, "stream": True,
                                                                 "messages": []},
                              {"x-api-key": v["token"]}, read=False)
            await r.read(100)
            w.transport.abort()
            for _ in range(200):
                await asyncio.sleep(0.02)
                if (await rig.status())["spent"]:
                    break
            assert (await rig.status())["spent"] == pytest.approx(USAGE_COST, abs=1e-4)
    run(go())


def test_a_broken_stream_counts_the_most_it_could_have_cost(tmp_path):
    async def go():
        async with Rig(tmp_path) as rig:
            v = await rig.visit()
            rig.api.replies.append(FakeAPI.stream(stop=False))
            await rig.messages(v["token"])
            spent = (await rig.status())["spent"]
            assert spent >= 1000 * 10 / 1e6          # at least max_tokens of output
            rig.api.replies.append(FakeAPI.json(400, {"type": "error", "error": {"type": "invalid_request_error",
                                                                                 "message": "no"}}))
            status, _, rest = await rig.messages(v["token"])
            assert status == 400 and parse(rest)["error"]["message"] == "no"
            assert (await rig.status())["spent"] == spent        # an API error costs nothing
    run(go())


def test_costs():
    assert kp.cost("claude-sonnet-5-5", USAGE) == pytest.approx(USAGE_COST)
    big = {"input_tokens": 150_000, "output_tokens": 0}
    assert kp.cost("claude-haiku-5-5", big) == pytest.approx(150_000 * 0.50 / 1e6)
    assert kp.cost("claude-haiku-5-5", {"input_tokens": 50_000}) == pytest.approx(50_000 * 0.10 / 1e6)
    # without the breakdown, cache writes count at the hour's rate
    assert kp.cost("claude-sonnet-5-5", {"cache_creation_input_tokens": 1_000_000}) == pytest.approx(4.0)
