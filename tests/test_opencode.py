"""The optional integrated OpenCode harness: host keys, the LLM gateway, and
the container/session wiring."""

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from adhocdocs import container, keys, llm_gateway, proxy
from adhocdocs.audit import AuditLog
from adhocdocs.matter import Matter


def test_keys_are_host_only_and_never_printed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert keys.status("anthropic") == {"provider": "anthropic", "configured": False, "source": None}
    keys.set("anthropic", "sk-ant-secret\n")
    assert keys.get("anthropic") == "sk-ant-secret"
    st = keys.status("anthropic")
    assert st["configured"] and st["source"] == "file" and "secret" not in json.dumps(st)
    path = keys.secrets_path()
    assert path.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-env")
    assert keys.get("anthropic") == "sk-ant-secret"          # the saved key wins
    keys.clear("anthropic")
    assert keys.get("anthropic") == "sk-from-env"            # then the environment
    assert keys.status("anthropic")["source"] == "environment"


def test_key_cli_reads_stdin(tmp_path, monkeypatch, capsys):
    from adhocdocs import cli
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("sys.stdin", type("In", (), {"isatty": lambda self: False,
                                                       "readline": lambda self: "sk-ant-via-stdin\n"})())
    cli.adhoc(["key", "set", "anthropic"])
    assert json.loads(capsys.readouterr().out)["configured"] is True
    cli.adhoc(["key", "status", "anthropic"])
    out = json.loads(capsys.readouterr().out)
    assert out["configured"] and "sk-ant" not in json.dumps(out)
    cli.adhoc(["key", "clear", "anthropic"])
    assert json.loads(capsys.readouterr().out)["configured"] is False


def test_gateway_injects_the_host_key_and_streams(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    seen = {}

    async def upstream(r, w):
        head = await r.readuntil(b"\r\n\r\n")
        length = 0
        for line in head.decode("latin-1").split("\r\n")[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1])
        body = await r.readexactly(length) if length else b""
        seen["head"] = head.decode("latin-1")
        seen["body"] = body
        w.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\n\r\n")
        w.write(b'{"ok":true}')
        await w.drain()
        w.close()

    async def run():
        up = await asyncio.start_server(upstream, "127.0.0.1", 0)
        port = up.sockets[0].getsockname()[1]

        async def local():
            return await asyncio.open_connection("127.0.0.1", port)

        monkeypatch.setattr(llm_gateway, "open_upstream", local)
        monkeypatch.setattr(llm_gateway, "AUDIT", (AuditLog(tmp_path / "audit"), "ses_1"))
        sock = str(tmp_path / "llm.sock")
        server = await asyncio.start_unix_server(llm_gateway.handle, sock)
        r, w = await asyncio.open_unix_connection(sock)
        w.write(b"POST /messages HTTP/1.1\r\nHost: 127.0.0.1:3129\r\nx-api-key: placeholder\r\n"
                b"Content-Type: application/json\r\nContent-Length: 3\r\n\r\n{}\n")
        await w.drain()
        response = await r.read()
        server.close(); up.close()
        return response

    response = asyncio.run(run())
    assert response.startswith(b"HTTP/1.1 200"), response
    assert response.endswith(b'{"ok":true}')
    assert seen["head"].startswith("POST /v1/messages ")          # a bare baseURL still reaches /v1
    assert "x-api-key: sk-ant-test" in seen["head"]
    assert "x-api-key: placeholder" not in seen["head"]
    events = list(AuditLog(tmp_path / "audit").read())
    assert events[-1]["source"] == "gateway" and events[-1]["status"] == 200
    assert events[-1]["request_bytes"] == 3


def test_gateway_uses_the_key_from_the_host_store(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    keys.set("anthropic", "sk-ant-real")
    seen = {}

    async def run():
        async def upstream(r, w):
            head = await r.readuntil(b"\r\n\r\n")
            seen["head"] = head.decode("latin-1")
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
            await w.drain()
            w.close()
        up = await asyncio.start_server(upstream, "127.0.0.1", 0)

        async def local():
            return await asyncio.open_connection("127.0.0.1", up.sockets[0].getsockname()[1])

        monkeypatch.setattr(llm_gateway, "open_upstream", local)
        sock = str(tmp_path / "llm.sock")
        server = await asyncio.start_unix_server(llm_gateway.handle, sock)
        r, w = await asyncio.open_unix_connection(sock)
        w.write(b"POST /v1/messages HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
        await w.drain()
        await r.read()
        server.close(); up.close()
    asyncio.run(run())
    assert "x-api-key: sk-ant-real" in seen["head"]


def test_upstream_path_accepts_either_base_url():
    assert llm_gateway.upstream_path("/messages") == "/v1/messages"
    assert llm_gateway.upstream_path("/v1/messages") == "/v1/messages"
    assert llm_gateway.upstream_path("/v1/messages?beta=1") == "/v1/messages?beta=1"


def test_opencode_session_args_keep_the_key_and_state_on_the_host(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    m = Matter.create(tmp_path / "m")
    args = container.session_args(m, "s1", tmp_path / "run", agent="opencode", tty=False)
    joined = " ".join(args)
    assert "ADHOC_AGENT=opencode" in joined
    assert f"{m.root}/opencode-home:/home/adhoc/opencode-home" in joined
    assert "claude-home" not in joined
    assert "HTTPS_PROXY" not in joined and "ADHOC_ALLOWLIST" not in joined
    assert "-e OPENCODE_PASSWORD" in joined and "-e OPENCODE_SERVER_PASSWORD" in joined
    assert "sk-secret" not in joined and "ANTHROPIC_API_KEY=sk-secret" not in joined
    assert "ANTHROPIC_API_KEY=" + container.API_KEY_PLACEHOLDER in joined
    assert "-it" not in joined and "--network none" in joined
    assert args[-1] == container.IMAGE


def test_opencode_session_needs_a_key(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    m = Matter.create(tmp_path / "m")
    with pytest.raises(container.ContainerError, match="API key"):
        container.open_session(m, "dana", terminal="beside", agent="opencode")


def test_bridge_offers_the_llm_gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("ADHOC_BRIDGE_TOKEN", "t")
    args = container.bridge_args("s1", ("s1-run", "s1-audit"))
    joined = " ".join(args)
    assert "llm=/run/adhoc/llm.sock" in joined


def test_relay_unix_to_tcp(tmp_path):
    async def run():
        async def echo(r, w):
            w.write(b"echo:" + await r.read(100))
            await w.drain()
            w.close()
        upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = upstream.sockets[0].getsockname()[1]
        sock = str(tmp_path / "svc.sock")
        relay = asyncio.create_task(proxy.relay_unix(sock, f"127.0.0.1:{port}"))
        await asyncio.sleep(0.2)
        r, w = await asyncio.open_unix_connection(sock)
        w.write(b"hi")
        await w.drain()
        out = await asyncio.wait_for(r.read(100), 5)
        relay.cancel(); upstream.close()
        return out
    assert asyncio.run(run()) == b"echo:hi"


def test_managed_opencode_config_locks_down_external_access():
    root = Path(__file__).parent.parent / "container" / "opencode"
    cfg = json.loads((root / "opencode.json").read_text(encoding="utf-8"))
    assert cfg["model"].startswith("anthropic/")
    assert cfg["providers"]["anthropic"]["settings"]["baseURL"] == "http://127.0.0.1:3129"
    policies = cfg["policies"]
    assert {"action": "provider.use", "resource": "*", "effect": "deny"} in policies
    assert {"action": "provider.use", "resource": "anthropic", "effect": "allow"} in policies
    for action in ("mcp.use", "websearch.use", "integration.connect"):
        assert {"action": action, "resource": "*", "effect": "deny"} in policies
    for resource in ("webfetch:*", "websearch:*", "question:*"):
        assert {"action": "tool.use", "resource": resource, "effect": "deny"} in policies
    assert cfg["plugins"] == ["./plugins/adhoc-audit"]
    assert (root / "plugins" / "adhoc-audit" / "index.js").is_file()
    assert (root / "agents" / "reader.md").is_file()
    assert "/etc/opencode/CLAUDE.md" in cfg["instructions"]

def test_gateway_upstream(monkeypatch):
    # the web demo forwards to its key proxy instead of the API
    for k in ("UPSTREAM_HOST", "UPSTREAM_PORT", "UPSTREAM_TLS"):
        monkeypatch.setattr(llm_gateway, k, getattr(llm_gateway, k))
    llm_gateway.set_upstream("https://keys.example.dev")
    assert (llm_gateway.UPSTREAM_HOST, llm_gateway.UPSTREAM_PORT, llm_gateway.UPSTREAM_TLS) == ("keys.example.dev", 443, True)
    assert llm_gateway.host_header() == "keys.example.dev"
    llm_gateway.set_upstream("http://127.0.0.1:8099/")
    assert (llm_gateway.UPSTREAM_PORT, llm_gateway.UPSTREAM_TLS) == (8099, False)
    assert llm_gateway.host_header() == "127.0.0.1:8099"
    with pytest.raises(SystemExit):
        llm_gateway.set_upstream("https://keys.example.dev/v1")
