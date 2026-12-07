import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

from adhocdocs import lists, view
from adhocdocs.ingest import ingest_paths
from adhocdocs.matter import Matter
from corpus_files import story

CORPUS = Path(__file__).parent.parent / "corpus"


@pytest.fixture
def m(tmp_path):
    m = Matter.create(tmp_path / "m")
    ingest_paths(m, story("okafor-d", "*.eml"), "okafor-d", "c")
    return Matter(m.root)


def test_socket_path_rule(tmp_path, monkeypatch):
    monkeypatch.delenv("ADHOC_VIEW_SOCKET", raising=False)
    m = Matter.create(tmp_path / "m")
    assert view.socket_path(m) == m.root / "run" / "viewer.sock"
    long = Matter.create(tmp_path / ("x" * 120))
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1")
    # the same hash the viewer computes (see viewer/src/api.rs)
    assert view.socket_path(long).parent.parent == Path("/run/user/1/adhocdocs")
    assert view.socket_path(long).name == "viewer.sock"
    assert view.service_socket(long, "x").parent == view.socket_path(long).parent      # services are per matter


def test_list_html(m, tmp_path):
    docs = [d for d in m.state.live_documents()]
    p = tmp_path / "a.list.jsonl"
    header, items = lists.new("Okafor", ["doc:" + d for d in docs], columns=["date", "name", "tags", "why"])
    items[0]["fields"] = {"why": "<b>first</b>"}
    items[0]["group"] = "G1"
    lists.write(p, header, items)
    files, seq = view.list_html(m, p)
    page = base64.b64decode(files["index.html"]).decode()
    assert seq == ["doc:" + d for d in docs]
    assert page.count("data-locator=") == len(docs) and "data-sequence" in page
    assert "&lt;b&gt;first&lt;/b&gt;" in page            # list fields are text, not HTML
    assert 'data-tags="doc:' in page and "G1 (1)" in page


def test_list_html_pages(m, tmp_path, monkeypatch):
    monkeypatch.setattr(view, "ROWS_PER_PAGE", 3)
    docs = m.state.live_documents()
    p = tmp_path / "a.list.jsonl"
    lists.write(p, *lists.new("All", ["doc:" + d for d in docs]))
    files, seq = view.list_html(m, p)
    assert len(files) == -(-len(docs) // 3) and len(seq) == len(docs)
    assert 'href="page2.html"' in base64.b64decode(files["index.html"]).decode()


def test_annotate_as_user(m):
    def run(req):
        return subprocess.run([sys.executable, "-m", "adhocdocs.cli", "adhoc", "--matter", str(m.root), "annotate-as-user",
                               "--user", "owen"], input=json.dumps(req), capture_output=True, text=True)
    r = run({"op": "define-tag", "tag": "hot", "hotkey": "h"})
    assert r.returncode == 0 and json.loads(r.stdout)["events"][0]["author"] == "user:owen"
    r = run({"op": "define-tag", "tag": "hot"})
    assert r.returncode == 1 and "already defined" in json.loads(r.stderr)["refused"]


def test_view_not_running(m, monkeypatch, tmp_path):
    monkeypatch.setenv("ADHOC_VIEW_SOCKET", str(tmp_path / "none.sock"))
    with pytest.raises(view.NotRunning):
        view.command(m, {"cmd": "state"})


def test_window_commands(m, monkeypatch, capsys):
    """What the view CLI sends for windows (the viewer itself is tested by hand: docs/VIEWER.md)."""
    from adhocdocs import cli
    sent = []
    monkeypatch.setattr(view, "command", lambda _m, c: sent.append(c) or {})
    doc = next(iter(m.state.documents))
    run = lambda *args: cli.view(["--matter", str(m.root), *args])
    run("window", "new", "--pane", "p2", "--layout", "split-v")
    run("window", "move", "--pane", "p2", "--window", "w1")
    run("window", "close", "--window", "w2")
    run("open", doc, "--new-window")
    run("open", doc, "--window", "w2", "--mode", "text")
    run("layout", "grid", "--window", "w2")
    assert sent[:3] == [{"cmd": "window-new", "pane": "p2", "layout": "split-v"},
                        {"cmd": "window-move", "pane": "p2", "window": "w1"},
                        {"cmd": "window-close", "window": "w2"}]
    assert sent[3]["new_window"] is True and "window" not in sent[3]
    assert sent[4]["window"] == "w2" and sent[4]["mode"] == "text" and "new_window" not in sent[4]
    assert sent[5] == {"cmd": "layout", "layout": "grid", "window": "w2"}
    with pytest.raises(SystemExit):
        run("window", "close")                       # which window?
    with pytest.raises(SystemExit):
        run("open", doc, "--window", "w2", "--new-window")
    assert len(sent) == 6
    # above the chat (#130): the pane goes to its own window's dock; --back to the documents
    run("side", "p3")
    run("side", "--back", "--window", "w2")
    assert sent[6:] == [{"cmd": "side", "pane": "p3"}, {"cmd": "side", "back": True, "window": "w2"}]
    for bad in (("side",), ("side", "p3", "--back")):
        with pytest.raises(SystemExit):
            run(*bad)


def test_inline_in_the_opencode_chat(m, tmp_path, monkeypatch, capsys):
    """`view list --inline` (#129): in an OpenCode session, kept for the chat to draw, not sent to the
    viewer; in a Claude Code session, a pane as usual, with a note."""
    from adhocdocs import cli
    sent = []
    monkeypatch.setattr(view, "command", lambda _m, c: sent.append(c) or {"pane": "p2"})
    path = tmp_path / "l.list.jsonl"
    lists.write(path, *lists.new("Camera footage", ["doc:" + d for d in sorted(m.state.documents)[:2]]))
    run = lambda *args: cli.view(["--matter", str(m.root), *args])

    monkeypatch.setenv("ADHOC_AGENT", "opencode")
    capsys.readouterr()
    run("list", str(path), "--inline")
    r = json.loads(capsys.readouterr().out)
    assert not sent and view.INLINE_ID.match(r["inline"]) and r["kind"] == "list" and r["title"] == "Camera footage"
    saved = json.loads((m.workspace / view.INLINE_DIR / f"{r['inline']}.json").read_text())
    assert saved["kind"] == "list" and "index.html" in saved["files"] and len(saved["sequence"]) == 2
    assert not {"link", "preview_new", "update", "window"} & set(saved)          # a pane's placement isn't kept

    monkeypatch.setenv("ADHOC_AGENT", "claude")
    run("list", str(path), "--inline")
    r = json.loads(capsys.readouterr().out)
    assert sent[0]["cmd"] == "pane" and "inline" not in sent[0] and r["pane"] == "p2" and "OpenCode" in r["note"]


# -- loose files (view files, view deliver; the viewer's Files pane is viewer/src/files.rs) ----------


def test_deliver_copies_without_overwriting_and_keeps_notes(m, tmp_path):
    (tmp_path / "memo.docx").write_bytes(b"memo")
    (tmp_path / "tables").mkdir()
    (tmp_path / "tables" / "a.csv").write_text("1,2")
    a = view.deliver(m, [tmp_path / "memo.docx", tmp_path / "tables"], "The draft you asked for")
    b = view.deliver(m, [tmp_path / "memo.docx"])
    d = m.workspace / "files" / "from-claude"
    assert [x["name"] for x in a + b] == ["memo.docx", "tables", "memo (2).docx"]
    assert (d / "tables" / "a.csv").read_text() == "1,2"
    assert json.loads((d / ".notes.json").read_text()) == {"memo.docx": "The draft you asked for", "tables": "The draft you asked for"}
    # a file Claude wrote there itself is left where it is
    (d / "made.xlsx").write_bytes(b"x")
    assert view.deliver(m, [d / "made.xlsx"], "Totals") == [{"name": "made.xlsx", "path": str(d / "made.xlsx")}]
    assert sorted(p.name for p in d.iterdir()) == [".notes.json", "made.xlsx", "memo (2).docx", "memo.docx", "tables"]
    with pytest.raises(FileNotFoundError):
        view.deliver(m, [tmp_path / "nope.pdf"])


def test_deliver_without_the_viewer(m, tmp_path, monkeypatch):
    monkeypatch.setenv("ADHOC_VIEW_SOCKET", str(tmp_path / "none.sock"))
    (tmp_path / "out.pdf").write_bytes(b"%PDF")
    r = subprocess.run([sys.executable, "-m", "adhocdocs.cli", "view", "--matter", str(m.root), "deliver", str(tmp_path / "out.pdf")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["delivered"][0]["name"] == "out.pdf" and "isn't running" in out["note"]


def test_loose_files_arent_work_product(m):
    """A list file the user hands Claude isn't one of the matter's lists."""
    up = m.workspace / "files" / "uploads"
    up.mkdir(parents=True)
    docs = m.state.live_documents()
    lists.write(up / "theirs.list.jsonl", *lists.new("Theirs", ["doc:" + d for d in docs]))
    lists.write(m.workspace / "mine.list.jsonl", *lists.new("Mine", ["doc:" + d for d in docs]))
    assert [r["file"] for r in lists.catalog(m.workspace)] == ["mine.list.jsonl"]


def test_files_commands(m, monkeypatch, tmp_path):
    from adhocdocs import cli
    sent = []
    monkeypatch.setattr(view, "command", lambda _m, c: sent.append(c) or {"pane": "p3"})
    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    cli.view(["--matter", str(m.root), "files"])
    cli.view(["--matter", str(m.root), "deliver", str(tmp_path / "a.pdf"), "--note", "Signed copy", "--window", "w2"])
    assert sent == [{"cmd": "files"}, {"cmd": "files", "show": "from-claude", "names": ["a.pdf"], "window": "w2"}]


def test_the_overview_opens_what_a_row_names(m):
    """`adhoc open-pane` (#111): the overview's rows open pages, lists, a tag's or a kind's
    documents, without Claude; only work product under workspace/ or work/ is opened."""
    from adhocdocs import annotations
    docs = list(m.state.live_documents())
    lp = m.root / "workspace" / "lists" / "k.list.jsonl"
    lp.parent.mkdir(parents=True)
    lists.write(lp, *lists.new("Key set", ["doc:" + d for d in docs[:2]]))
    r = view.pane_for(m, "list", "workspace/lists/k.list.jsonl")
    assert r["kind"] == "list" and r["title"] == "Key set" and len(r["sequence"]) == 2 and r["preview"]
    page = m.root / "workspace" / "memo.md"
    page.write_text("# A memo\n\nNothing quoted yet.\n", encoding="utf-8")
    r = view.pane_for(m, "page", "workspace/memo.md")
    assert r["kind"] == "page" and r["title"] == "A memo" and "A memo" in base64.b64decode(r["files"]["index.html"]).decode()
    # a tag's documents, every email, every document, a name's documents
    annotations.write(m, "user:u", {"op": "define-tag", "tag": "hot"})
    annotations.write(m, "user:u", {"op": "tag", "tag": "hot", "target": {"doc": docs[0]}})
    r = view.pane_for(Matter(m.root), "tagged", "hot")
    assert r["title"] == "Tagged hot" and r["sequence"] == ["doc:" + docs[0]]
    emails = view.pane_for(m, "docs", "kind:email")["sequence"]
    assert 0 < len(emails) < len(docs)                      # the attachments aren't emails
    assert len(view.pane_for(m, "docs", "all")["sequence"]) == len(docs)
    assert view.pane_for(m, "search", "Okafor")["sequence"]
    # an explore map, at its lobby (#112)
    from adhocdocs import explore
    explore.new(m, "pallet", ["doc:" + docs[0]], title="The pallet")
    r = view.pane_for(m, "map", "pallet")
    assert r["kind"] == "explore" and r["title"] == "The pallet" and r["preview"]
    assert 'data-map="pallet"' in base64.b64decode(r["files"]["index.html"]).decode()
    # an entity or person: their room in the latest map that has one, or a new map about them (#113)
    addr = sorted(explore.Ctx(m, "user:u").mail)[0]
    r = view.pane_for(m, "about", "person:" + addr, by="user:user:u")
    assert r["map"].startswith("about-") and r["room"].startswith("person-")
    header, rooms = explore.load(m, r["map"])
    assert header["by"] == "user:u" and rooms["lobby"]["title"] == "Where to start" and r["room"] in rooms
    again = view.pane_for(m, "about", "person:" + addr)
    assert (again["map"], again["room"]) == (r["map"], r["room"])           # not a second map
    annotations.write(m, "user:u", {"op": "define-entity", "name": "Dana Okafor", "kind": "person"})
    eid = next(iter(explore.Ctx(Matter(m.root), "user:u").ann.entities))   # the log gives it its ID
    r = view.pane_for(Matter(m.root), "about", "entity:" + eid)
    assert r["room"].startswith("ent-") and r["title"] == "Dana Okafor"
    with pytest.raises(view.OpenError):
        view.pane_for(m, "about", "person:nobody@nowhere.example")
    # a document's Explore button: a map that starts from it, the same one the next time (#134)
    r = view.pane_for(m, "from", "doc:" + docs[1])
    header, rooms = explore.load(m, r["map"])
    assert r["map"].startswith("from-") and rooms[r["room"]]["ref"] == "doc:" + docs[1] and rooms[r["room"]]["explored"]
    assert header["from"] == "doc:" + docs[1] and [x["to"] for x in rooms["lobby"]["exits"]] == [r["room"]]
    assert (view.pane_for(m, "from", "doc:" + docs[1])["map"]) == r["map"]
    # a room of a map in a tab of its own: a copy of the map that starts there (#131)
    explore.add(m, "pallet", "question:Who signed?", frm="doc:" + docs[0], by="claude")
    _, old = explore.load(m, "pallet")
    q = explore.find(old, "question:Who signed?")["room"]
    explore.set_work(m, "pallet", q, "bears", state="running")
    r = view.pane_for(m, "branch", f"pallet/{q}", by="user:u")
    header, rooms = explore.load(m, r["map"])
    assert r["room"] == q and r["title"] == "Who signed?" and header["from"] == {"map": "pallet", "room": q}
    assert [x["to"] for x in rooms["lobby"]["exits"]] == [q] and set(old) == set(rooms)
    assert "work" not in rooms[q]                         # the agent at work writes to the old map
    assert explore.load(m, "pallet")[1][q]["work"]["bears"]["state"] == "running"
    assert view.pane_for(m, "branch", f"pallet/{q}")["map"] != r["map"]     # each a map of its own
    with pytest.raises(view.OpenError):
        view.pane_for(m, "branch", "pallet/no-such-room")
    # nothing outside the work product, and only the filters the overview uses
    for what, ref in [("page", "matter.toml"), ("page", "workspace/../matter.toml"), ("list", "/etc/passwd"),
                      ("list", "workspace/lists/none.list.jsonl"), ("docs", "date:2026"), ("docs", "kind:a b"), ("map", "none"), ("map", "../x"), ("x", "y")]:
        with pytest.raises(view.OpenError):
            view.pane_for(m, what, ref)
