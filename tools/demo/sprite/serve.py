"""The demo sprite's one service: a visit's session, served to a browser.

A sprite is the sandbox (it can't run the session container), so this does
on the sprite what `adhoc open --listen` does around the container: the
matter's annotation and audit APIs on sockets, and the viewer on :8080 with
Claude Code in its terminal (session.sh). Claude Code and the viewer's own
agents reach the model through the demo's key proxy
(tools/demo/keyproxy), with the visit's token as their key: there is no
real key on the sprite.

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

import http.server
import json
import os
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
SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"
WAITING = b"""<!doctype html><meta charset=utf-8><title>adhocdocs demo</title>
<meta http-equiv=refresh content=2><body style="font:16px system-ui;margin:3em">
Getting a machine ready for you&hellip;</body>"""


def log(**kw):
    print(json.dumps({"at": time.strftime("%H:%M:%S"), **kw}), file=sys.stderr, flush=True)


class Waiting(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(503)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Retry-After", "2")
        self.send_header("Content-Length", str(len(WAITING)))
        self.end_headers()
        self.wfile.write(WAITING)

    def log_message(self, *a):
        pass


def wait_for_visit() -> dict:
    """Answers "getting ready" on the port until the visit's file is there."""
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
    if server:
        server.shutdown()
        server.server_close()
    return visit


def claude_home(token: str):
    """Claude Code as after its first run: the visit's key accepted (Claude
    Code asks about a key from the environment otherwise), the workspace
    trusted, its tools allowed (the sprite is the sandbox)."""
    home = MATTER / "claude-home"
    home.mkdir(mode=0o700, exist_ok=True)
    (home / ".claude.json").write_text(json.dumps({
        "hasCompletedOnboarding": True,
        "theme": "light",
        "customApiKeyResponses": {"approved": [token[-20:]], "rejected": []},
        # /matter is a link: trusted as Claude's instructions name it and as Claude Code finds it
        "projects": {str(p): {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
                     for p in {MATTER / "workspace", MATTER.resolve() / "workspace"}},
    }, indent=1))
    (home / "settings.json").write_text(json.dumps({
        "model": SONNET,
        "permissions": {"allow": ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "TodoWrite"]},
    }, indent=1))


def session_env(visit: dict, sockets: Path) -> dict:
    from adhocdocs import container
    from adhocdocs.matter import Matter
    m = Matter(MATTER)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_"))}
    env.update(container.SESSION_ENV)
    env.pop("BROWSER", None)
    env.pop("ADHOC_SIGNIN_SOCKET", None)
    env.update({
        "ADHOC_MATTER": str(MATTER),
        "ADHOC_VIEW_SOCKET": str(sockets / "viewer.sock"),
        "ADHOC_ANN_SOCKET": str(sockets / "annotations.sock"),
        "ADHOC_AUDIT_SOCKET": str(sockets / "audit" / "audit.sock"),
        "CLAUDE_CONFIG_DIR": str(MATTER / "claude-home"),
        "ADHOC_AGENT": "claude",
        "ADHOC_MATTER_NAME": "demo",
        "ADHOC_MATTER_ID": m.id or "",
        "ADHOC_POOL_FOUNDER": m.config.get("founder", ""),
        # the model, for Claude Code and the viewer's agents alike: through the proxy, on the visit's token
        "ANTHROPIC_BASE_URL": visit["proxy"].rstrip("/"),
        "ANTHROPIC_API_KEY": visit["token"],
        "ANTHROPIC_MODEL": SONNET,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": SONNET,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": SONNET,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": HAIKU,
        "ANTHROPIC_SMALL_FAST_MODEL": HAIKU,
        "DISABLE_AUTOUPDATER": "1",
        # no claude.ai billing marker at the head of the system prompt: with an API key it's
        # refused as "credit balance too low" (as container.API_ENV says)
        "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "ADHOC_WEB_TOKEN": visit["web_token"],
        "ADHOC_NO_SYNC": "1",
    })
    return env


def banner(visit: dict) -> str:
    return (f"This is the adhocdocs demo: a sample dispute, with Claude Code (Sonnet) beside it. "
            f"Your visit has {visit.get('minutes', 30):g} minutes and ${visit.get('budget', 2.5):.2f} of Claude. "
            f"Nothing you do here is kept.")


def run_visit(visit: dict) -> int:
    from adhocdocs.audit import AuditLog
    from adhocdocs.matter import new_event_id
    from adhocdocs.view import annotate_command, viewer_binary
    shutil.rmtree(RUN, ignore_errors=True)
    sockets = RUN
    (sockets / "audit").mkdir(parents=True, mode=0o700)
    claude_home(visit["token"])
    (MATTER / "run").mkdir(exist_ok=True)
    env = session_env(visit, sockets)
    session = "ses_" + new_event_id().removeprefix("ev_")
    py = [sys.executable, "-m", "adhocdocs.cli", "adhoc", "--matter", str(MATTER)]
    logs = MATTER / "run"
    started = []

    def spawn(cmd, name):
        with open(logs / f"{name}.log", "ab") as f:
            p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        started.append(p)
        return p

    try:
        spawn(py + ["ann-api", "--socket", str(sockets / "annotations.sock")], "ann-api")
        spawn(py + ["audit-api", "--socket", str(sockets / "audit" / "audit.sock"), "--session", session],
              "audit-api")
        for sock in ("annotations.sock", "audit/audit.sock"):
            for _ in range(100):
                if (sockets / sock).exists():
                    break
                time.sleep(0.1)
            else:
                raise SystemExit(f"{sock} did not start; see {logs}")
        AuditLog(MATTER / "audit").append(
            session=session, source="launcher", kind="session-start", user="visitor", container=None,
            agent="claude", demo=True)
        viewer = spawn([viewer_binary(), "--matter", str(MATTER.resolve()), "--user", "visitor",
                        "--socket", str(sockets / "viewer.sock"), "--annotate", annotate_command(),
                        "--listen", f"0.0.0.0:{PORT}", "--dock", "beside", "--banner", banner(visit),
                        "--run", str(HERE / "session.sh")], "viewer")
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
    visit = wait_for_visit()
    log(visit="started", minutes=visit.get("minutes"))
    sys.exit(run_visit(visit))


if __name__ == "__main__":
    main()
