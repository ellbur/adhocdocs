"""The demo sprite's waiting page (tools/demo/sprite/serve.py): while a visit
starts it holds the page's request open, since a sprite with no connection is
paused within seconds."""

import http.client
import importlib.util
import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest


@pytest.fixture
def serve(tmp_path, monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("ADHOC_DEMO_PORT", str(port))
    monkeypatch.setenv("ADHOC_DEMO_VISIT", str(tmp_path / "visit.json"))
    monkeypatch.setenv("ADHOC_DEMO_FRONT", str(tmp_path / "front.json"))
    spec = importlib.util.spec_from_file_location(
        "demo_serve", Path(__file__).parent.parent / "tools" / "demo" / "sprite" / "serve.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.LONG_POLL = 5
    (tmp_path / "front.json").write_text(json.dumps({"url": "https://front.example/demo/"}))
    got = {}
    t = threading.Thread(target=lambda: got.update(zip(("visit", "server"), mod.wait_for_visit())), daemon=True)
    t.start()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), 0.1).close()
            break
        except OSError:
            time.sleep(0.1)
    yield mod, port, tmp_path, t, got


def get(port, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/?token=x", headers=headers or {})
    r = c.getresponse()
    return r.status, r.getheader("X-Demo-Waiting"), r.read().decode()


def test_the_page_and_its_long_poll(serve):
    mod, port, tmp, t, got = serve
    # each answer closes its connection (a proxy that kept one would keep asking this
    # page after the viewer has the port)
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/")
    r = c.getresponse()
    r.read()
    assert r.version == 10 and r.getheader("Connection") == "close"
    status, waiting, body = get(port)
    assert status == 503 and waiting == "1" and "X-Demo-Wait" in body and "https://front.example/demo/" in body
    # no visit: answered at once
    t0 = time.time()
    assert get(port, {"X-Demo-Wait": "1"})[2] == "idle" and time.time() - t0 < 1

    (tmp / "visit.json").write_text(json.dumps({"token": "t", "proxy": "https://p", "web_token": "w"}))
    t.join(5)
    assert got["visit"]["web_token"] == "w"
    # a visit starting: held until the viewer is about to take the port
    answer = {}
    poll = threading.Thread(target=lambda: answer.update(r=get(port, {"X-Demo-Wait": "1"})))
    t0 = time.time()
    poll.start()
    time.sleep(1)
    assert poll.is_alive()
    mod.stop_waiting(got["server"])
    poll.join(5)
    assert answer["r"][2] == "ready" and 1 <= time.time() - t0 < 3
