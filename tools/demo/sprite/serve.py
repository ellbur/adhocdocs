"""The demo sprite's one service: a visit's session, served to a browser.

A sprite is the sandbox (it can't run the session container), so this does
on the sprite what `adhoc open --listen` does around the container: the
matter's annotation and audit APIs on sockets, and the viewer on :8080 with
OpenCode's chat pane beside the documents (session.sh runs `opencode serve`,
as container/adhoc-session does; docs/OPENCODE.md). OpenCode and the
viewer's own agents reach the model as they do in a session: over HTTP to
127.0.0.1:3129, with a placeholder key, to the LLM gateway, which here
forwards to the demo's key proxy (tools/demo/keyproxy) with the visit's
token. There is no real key on the sprite.

(Not Claude Code: on an API key, the API refuses interactive Claude Code's
requests as "credit balance too low", though it serves the same key's
others. OpenCode's chat pane also gives the page more to work with.)

Until a visit is given to the sprite, :8080 answers "getting ready" and
this waits for the visit's file, which the dispatcher writes:

    /srv/visit.json  {"token": "<visit token>", "proxy": "https://…",
                      "web_token": "<the link's token>", "minutes": 30,
                      "budget": 2.5}

The sprite's URL is then https://<sprite>…/?token=<web_token>. When the
visit is over the dispatcher restores the sprite to its "ready" checkpoint,
which has no visit file, so the next start waits again.

Run by `sprite-env services` (setup.sh), which restarts it if it stops.
"""

import html
import http.server
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

MATTER = Path(os.environ.get("ADHOC_DEMO_MATTER", "/matter"))
VISIT = Path(os.environ.get("ADHOC_DEMO_VISIT", "/srv/visit.json"))
RUN = Path(os.environ.get("ADHOC_DEMO_RUN", "/srv/run"))
HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("ADHOC_DEMO_PORT", "8080"))
API_PORT = 3129                  # container.API_PORT: where OpenCode's config sends it
FRONT = Path(os.environ.get("ADHOC_DEMO_FRONT", "/srv/front.json"))
WAITING = """<!doctype html><meta charset=utf-8><title>adhocdocs demo</title>
<meta http-equiv=refresh content=2><body style="font:16px system-ui;margin:3em">
<p>Getting a machine ready for you&hellip;</p>{back}</body>"""


def waiting_page() -> bytes:
    """While no visit is given. The dispatcher leaves its own URL in /srv/front.json,
    for a visitor who comes back here after their visit has ended."""
    back = ""
    try:
        url = json.loads(FRONT.read_text()).get("url", "")
        if url.startswith(("https://", "http://")):
            back = (f'<p style="color:#555">If your visit has ended, you can start a new one at '
                    f'<a href="{html.escape(url)}">{html.escape(url)}</a>.</p>')
    except (OSError, ValueError, AttributeError):
        pass
    return WAITING.format(back=back).encode()


def log(**kw):
    print(json.dumps({"at": time.strftime("%H:%M:%S"), **kw}), file=sys.stderr, flush=True)


class Waiting(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(503)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Retry-After", "2")
        body = waiting_page()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def wait_for_visit():
    """Answers "getting ready" on the port until the visit's file is there; returns the
    visit, and the server still answering (stop_waiting ends it)."""
    server = None
    try:
        server = http.server.ThreadingHTTPServer(("", PORT), Waiting)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    except OSError as e:
        log(note=f"not answering while waiting: {e}")
    log(waiting=str(VISIT))
    while True:
        try:
            visit = json.loads(VISIT.read_text())
            if visit.get("token") and visit.get("proxy") and visit.get("web_token"):
                break
        except (OSError, ValueError):
            pass
        time.sleep(0.25)
    return visit, server


def stop_waiting(server):
    """The "getting ready" page goes just before the viewer takes the port: until then
    a visitor sent here gets it (and its refresh), not the sprite's own 502."""
    if server:
        server.shutdown()
        server.server_close()


def session_env(visit: dict, sockets: Path) -> dict:
    """The session's environment, as container.session_args gives an OpenCode
    session, with the sprite's paths."""
    from adhocdocs import container
    from adhocdocs.matter import Matter
    m = Matter(MATTER)
    home = MATTER / "opencode-home"
    password = secrets.token_hex(32)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_", "OPENCODE_"))}
    env.update(container.SESSION_ENV)
    for k in ("BROWSER", "ADHOC_SIGNIN_SOCKET", "CLAUDE_CONFIG_DIR"):
        env.pop(k, None)
    env.update({
        "ADHOC_MATTER": str(MATTER),
        "ADHOC_VIEW_SOCKET": str(sockets / "viewer.sock"),
        "ADHOC_ANN_SOCKET": str(sockets / "annotations.sock"),
        "ADHOC_AUDIT_SOCKET": str(sockets / "audit" / "audit.sock"),
        "ADHOC_AGENT": "opencode",
        "ADHOC_MATTER_NAME": "demo",
        "ADHOC_MATTER_ID": m.id or "",
        "ADHOC_POOL_FOUNDER": m.config.get("founder", ""),
        # the model, for OpenCode (/etc/opencode/opencode.json) and the viewer's agents alike:
        # the gateway on loopback, which puts the visit's token in place of this
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{container.API_PORT}",
        "ANTHROPIC_API_KEY": container.API_KEY_PLACEHOLDER,
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "ADHOC_OPENCODE_PORT": str(container.OPENCODE_PORT),
        # the viewer reaches `opencode serve` with it (agent.rs)
        "OPENCODE_PASSWORD": password,
        "OPENCODE_SERVER_PASSWORD": password,
        "ADHOC_WEB_TOKEN": visit["web_token"],
        "ADHOC_NO_SYNC": "1",
    })
    return env


def banner(visit: dict) -> str:
    return (f"This is the adhocdocs demo: a sample dispute, with Claude (Sonnet) to ask about it. "
            f"Your visit has {visit.get('minutes', 30):g} minutes and ${visit.get('budget', 2.5):.2f} of Claude. "
            f"Nothing you do here is kept.")


def run_visit(visit: dict, waiting=None) -> int:
    from adhocdocs.audit import AuditLog
    from adhocdocs.matter import new_event_id
    from adhocdocs.view import annotate_command, viewer_binary
    shutil.rmtree(RUN, ignore_errors=True)
    sockets = RUN
    (sockets / "audit").mkdir(parents=True, mode=0o700)
    (MATTER / "opencode-home").mkdir(mode=0o700, exist_ok=True)
    (MATTER / "run").mkdir(exist_ok=True)
    env = session_env(visit, sockets)
    session = "ses_" + new_event_id().removeprefix("ev_")
    py = [sys.executable, "-m", "adhocdocs.cli", "adhoc", "--matter", str(MATTER)]
    logs = MATTER / "run"
    started = []

    def spawn(cmd, name, env=env):
        with open(logs / f"{name}.log", "ab") as f:
            p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        started.append(p)
        return p

    try:
        spawn(py + ["ann-api", "--socket", str(sockets / "annotations.sock")], "ann-api")
        spawn(py + ["audit-api", "--socket", str(sockets / "audit" / "audit.sock"), "--session", session],
              "audit-api")
        # the model: the gateway alone has the visit's token, and forwards to the key proxy
        spawn([sys.executable, "-m", "adhocdocs.llm_gateway", "--unix", str(sockets / "llm.sock"),
               "--upstream", visit["proxy"].rstrip("/"), "--audit", str(MATTER / "audit"), "--session", session],
              "llm-gateway", env={**env, "ANTHROPIC_API_KEY": visit["token"]})
        spawn([sys.executable, "-m", "adhocdocs.proxy", "relay", f"127.0.0.1:{API_PORT}", str(sockets / "llm.sock")],
              "llm-relay")
        for sock in ("annotations.sock", "audit/audit.sock", "llm.sock"):
            for _ in range(100):
                if (sockets / sock).exists():
                    break
                time.sleep(0.1)
            else:
                raise SystemExit(f"{sock} did not start; see {logs}")
        AuditLog(MATTER / "audit").append(
            session=session, source="launcher", kind="session-start", user="visitor", container=None,
            agent="opencode", demo=True)
        stop_waiting(waiting)
        viewer = spawn([viewer_binary(), "--matter", str(MATTER.resolve()), "--user", "visitor",
                        "--socket", str(sockets / "viewer.sock"), "--annotate", annotate_command(),
                        "--listen", f"0.0.0.0:{PORT}", "--dock", "beside", "--banner", banner(visit),
                        "--agent", "opencode", "--run", str(HERE / "session.sh")], "viewer")
        log(serving=PORT, session=session)
        return viewer.wait()
    finally:
        for p in started:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        for p in started:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)


def main():
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    visit, waiting = wait_for_visit()
    log(visit="started", minutes=visit.get("minutes"))
    sys.exit(run_visit(visit, waiting))


if __name__ == "__main__":
    main()
