"""Build the web demo's matter: the web corpus (tools/corpus/build_web.py)
ingested and indexed, with some of Claude's work already done, packed as
a tarball for each visitor's machine to unpack.

    uv run python tools/demo/build_matter.py OUT [--seed] [--tar FILE]

OUT gets corpus/ (the web corpus) and matter/ (the matter, named "demo").
All indexes are built, semantic included, so a visitor's machine embeds
nothing.

--seed then has Claude (Sonnet) do what a visitor would otherwise start
with: set up the dispute's issues, people and things, and write a
chronology. It runs Claude Code in the usual session container
(`adhoc open --no-viewer`), on this machine's API key (`adhoc key`),
which the host's LLM gateway adds to its requests; once, for a dollar or
two. What it wrote is the matter's work and
annotations, as in any session.

--tar packs the matter as FILE (.tar.gz), without what belongs to this
machine: its session leftovers, audit log and signing key.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MODEL = "claude-sonnet-5-5"
NAME = "demo"

# What Claude does before the first visitor arrives: the prompts the
# screenshot scenarios start from (tools/screenshots/scenarios).
SEED = [
    "Set up the main issues in this dispute, and record the key people and things and how they connect.",
    "Write a chronology of the key events about the Q-3 pallet, as a list with dates.",
]

# Left out of the tarball: the last session's state, Claude Code's own home
# (the visitor's machine starts its own), the audit log of the sessions that
# built it (they name this machine's user), and this installation's identity
# and signing key (sync/: a copy makes its own, adhocdocs.origin).
LEAVE_OUT = {"run", "claude-home", "audit", "sync"}


def adhoc(*args, **kw):
    return subprocess.run(["uv", "run", "--project", str(REPO), "adhoc", *args], check=True, **kw)


def build(out: Path):
    corpus, matter = out / "corpus", out / "matter" / NAME
    t = time.time()
    subprocess.run([sys.executable, str(REPO / "tools" / "corpus" / "build_web.py"), "--force", str(corpus)],
                   check=True)
    if matter.exists():
        shutil.rmtree(matter)
    matter.parent.mkdir(parents=True, exist_ok=True)
    adhoc("init", str(matter), stdout=subprocess.DEVNULL)
    adhoc("--matter", str(matter), "ingest", "--manifest", str(corpus / "manifest.toml"), stdout=subprocess.DEVNULL)
    subprocess.run(["uv", "run", "--project", str(REPO), "idx", "--matter", str(matter), "update"], check=True,
                   stdout=subprocess.DEVNULL)
    print(f"matter built in {time.time() - t:.0f} s: {matter}")
    return matter


def claude_home(matter: Path):
    """Claude Code's settings in the session, as after a first run: the API
    key (the placeholder the session sees) accepted, the workspace trusted,
    its tools allowed (the container is the sandbox)."""
    from adhocdocs import container
    home = matter / "claude-home"
    home.mkdir(mode=0o700, exist_ok=True)
    (home / ".claude.json").write_text(json.dumps({
        "hasCompletedOnboarding": True,
        "customApiKeyResponses": {"approved": [container.API_KEY_PLACEHOLDER[-20:]], "rejected": []},
        "projects": {"/matter/workspace": {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}},
    }, indent=1), encoding="utf-8")
    (home / "settings.json").write_text(json.dumps({"permissions": {
        "allow": ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "TodoWrite"]}}, indent=1), encoding="utf-8")


def seed(matter: Path, sockets: Path):
    """Claude Code in the session container, on the API key: this machine's
    LLM gateway adds the key to its requests (the container never has it)."""
    claude_home(matter)
    sockets.mkdir(parents=True, exist_ok=True)
    sock = sockets / "llm.sock"
    sock.unlink(missing_ok=True)
    gw = subprocess.Popen(["uv", "run", "--project", str(REPO), "python", "-m", "adhocdocs.llm_gateway",
                           "--unix", str(sock)])
    try:
        for _ in range(100):
            if sock.exists():
                break
            time.sleep(0.1)
        else:
            raise SystemExit("the LLM gateway didn't start")
        cost = 0.0
        for i, prompt in enumerate(SEED):
            print(f"Claude: {prompt}", flush=True)
            t = time.time()
            r = adhoc("open", str(matter), "--no-viewer", "--terminal", "here", "--api-socket", str(sock), "--",
                      "claude", "-p", prompt, "--model", MODEL, "--permission-mode", "dontAsk",
                      "--output-format", "json", *(["--continue"] if i else []),
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
            res = json.loads(r.stdout.strip().splitlines()[-1])
            if res.get("is_error"):
                raise SystemExit(f"Claude failed: {res.get('result')}")
            cost += res.get("total_cost_usd") or 0
            print(f"  done in {time.time() - t:.0f} s, {res.get('num_turns')} turns, "
                  f"${res.get('total_cost_usd') or 0:.2f}\n{res.get('result', '')}\n", flush=True)
        print(f"seeding cost ${cost:.2f}")
    finally:
        gw.terminate()


def pack(matter: Path, dest: Path):
    def keep(ti: tarfile.TarInfo):
        parts = Path(ti.name).parts
        if len(parts) > 1 and parts[1] in LEAVE_OUT:
            return None
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = ""
        return ti
    with tarfile.open(dest, "w:gz") as tar:
        tar.add(matter, arcname=matter.name, filter=keep)
    print(f"packed {dest}: {dest.stat().st_size / 1e6:.1f} MB")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("out", type=Path, help="where to build (corpus/ and matter/ go here)")
    ap.add_argument("--seed", action="store_true", help="have Claude do the first analysis (uses the API key)")
    ap.add_argument("--tar", type=Path, help="pack the matter as this .tar.gz")
    a = ap.parse_args()
    matter = build(a.out.resolve())
    if a.seed:
        seed(matter, a.out.resolve() / "sockets")
    if a.tar:
        pack(matter, a.tar)


if __name__ == "__main__":
    main()
