"""Exploring a matter room by room (docs/EXPLORE.md): a map Claude starts with
a few anchors and adds rooms to where the user asks, shown so that what is
far from the user's room stays folded."""
import base64
import json
import re
from pathlib import Path

import pytest

from adhocdocs import cli, explore
from adhocdocs.ingest import ingest_paths
from adhocdocs.matter import Matter

CORPUS = Path(__file__).parent.parent / "corpus"
FILES = [CORPUS / "okafor-d" / "2026-03-09_RE_INV-2026-0347_past-due.eml",
         CORPUS / "muller-z" / "2026-03-09_RE_INV-2026-0347_past-due.eml",
         CORPUS / "kettering-t" / "2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml",
         CORPUS / "voss-r" / "2026-03-06_INV-2026-0347_reminder.eml",
         CORPUS / "okafor-d" / "call-notes-bellwether-2026-03.txt"]


@pytest.fixture
def m(tmp_path):
    m = Matter.create(tmp_path / "m")
    ingest_paths(m, FILES, "x", "c")
    return Matter(m.root)


def emails(m):
    ctx = explore.Ctx(m)
    return ctx, {a: x for a, x in ctx.mail.items() if x["sent"]}


def html_of(m, name):
    return base64.b64decode(explore.render(*explore.load(m, name))["index.html"]).decode()


def room_html(doc, rid):
    s = doc[doc.index(f'data-room="{rid}"'):]
    return s[:s.index("</section><section") if "</section><section" in s else len(s)]


def test_a_map_starts_with_a_few_anchors(m):
    ctx, senders = emails(m)
    person = sorted(senders)[0]
    email = senders[person]["sent"][0]
    header, rooms = explore.new(m, "t", ["doc:" + email, "person:" + person, 'search:"past due"'],
                                title="Start", note="Why these", notes={"doc:" + email: "the first one"})
    lobby = rooms["lobby"]
    assert lobby["note"] == "Why these" and len(lobby["exits"]) == 3
    anchors = [rooms[x["to"]] for x in lobby["exits"]]
    assert [a["kind"] for a in anchors] == ["doc", "person", "search"]
    assert all(a["explored"] for a in anchors)                      # one step out is ready to walk
    assert anchors[0]["note"] == "the first one"
    # an email's exits are its people, from the headers; they are rooms, not explored yet
    people = [rooms[x["to"]] for x in anchors[0]["exits"] if rooms[x["to"]]["kind"] == "person"]
    assert people and not all(p["explored"] for p in people)
    assert any(x["rel"] == "found" for x in anchors[2]["exits"])
    with pytest.raises(explore.ExploreError):
        explore.new(m, "t", ["doc:" + email])                         # exists
    assert explore.path_of(m, "t").exists() and explore.names(m) == ["t"]


def test_explore_this_adds_rooms_where_the_user_is(m):
    ctx, senders = emails(m)
    a, b = sorted(senders)[:2]
    explore.new(m, "t", ["person:" + a], graph=False)
    _, rooms = explore.load(m, "t")
    start = rooms[rooms["lobby"]["exits"][0]["to"]]
    assert not start["explored"] and start["exits"] == []
    # the user stands in it and says "explore this"
    r = explore.add(m, "t", start["room"], note="who this is")
    _, rooms = explore.load(m, "t")
    assert r["explored"] and r["exits_added"] > 0 and r["new_rooms"]
    assert rooms[start["room"]]["note"] == "who this is"
    # a room of Claude's own, joined where the user is
    q = explore.add(m, "t", "question:Who signed?", frm=start["room"], rel="nobody says", note="no email names them",
                    graph=False)
    _, rooms = explore.load(m, "t")
    assert rooms[q["room"]]["kind"] == "question" and rooms[q["room"]]["explored"]
    assert {"to": q["room"], "rel": "nobody says", "by": "claude"} in rooms[start["room"]]["exits"]
    # the same room again is the same room: no second copy, no second exit
    again = explore.add(m, "t", "question:Who signed?", frm=start["room"], graph=False)
    _, rooms2 = explore.load(m, "t")
    assert again["new_rooms"] == [] and len(rooms2) == len(rooms)
    assert sum(1 for x in rooms2[start["room"]]["exits"] if x["to"] == q["room"]) == 1
    # an exit Claude found between two rooms
    other = next(x["to"] for x in rooms2[start["room"]]["exits"] if rooms2[x["to"]]["kind"] == "doc")
    explore.join(m, "t", q["room"], other, "the closest document")
    _, rooms3 = explore.load(m, "t")
    assert any(x["to"] == other for x in rooms3[q["room"]]["exits"])
    with pytest.raises(explore.ExploreError):
        explore.add(m, "t", "question:x", frm="no-such-room")
    with pytest.raises(explore.ExploreError):
        explore.add(m, "t", "issue:nothing")
    with pytest.raises(explore.ExploreError, match="no email to or from"):
        explore.add(m, "t", "person:nobody@nowhere.example")


def test_what_is_far_from_the_room_stays_folded(m, monkeypatch):
    ctx, senders = emails(m)
    person = max(senders, key=lambda a: len(senders[a]["sent"]) + len(senders[a]["received"]))
    monkeypatch.setattr(explore, "EXITS_SHOWN", 1)
    explore.new(m, "t", ["person:" + person])
    _, rooms = explore.load(m, "t")
    anchor = rooms[rooms["lobby"]["exits"][0]["to"]]
    doc = html_of(m, "t")
    # every room is in the page, for the viewer to show one at a time
    assert 'data-rooms data-map="t" data-start="lobby"' in doc
    assert doc.count('<section class="ex-room"') == len(rooms)
    here = room_html(doc, anchor["room"])
    # its own exits: the first of each kind in full, the rest folded
    assert "more</summary>" in here
    # the lobby is reached by "start", not listed as an exit
    assert 'href="#room-lobby">start</a>' in here and "Back to the start" not in here
    # from the lobby, the anchor's exits are two steps away: only counted, then folded as elsewhere
    lobby = room_html(doc, "lobby")
    far = [x["to"] for x in anchor["exits"]]
    shown_exits = re.findall(r'class="ex-exit"[^>]*>.*?href="#room-([^"]+)"', lobby)
    assert shown_exits == [anchor["room"]]
    assert f"→ {len(far)}" in lobby
    assert "Elsewhere on the map:" in lobby and f"{len(far)} not explored yet" in lobby
    assert lobby.index("<details class=\"ex-elsewhere\"") > lobby.index("ex-group")


def test_where_the_user_is_tells_claude_what_this_is(m):
    ctx, senders = emails(m)
    person = sorted(senders)[0]
    explore.new(m, "t", ["person:" + person])
    header, rooms = explore.load(m, "t")
    rid = rooms["lobby"]["exits"][0]["to"]
    s = explore.summary(header, rooms, {"room": rid, "path": ["lobby", rid]})
    assert s["here"]["room"] == rid and s["here"]["kind"] == "person"
    assert any(x["room"] == "lobby" for x in s["here"]["exits"]) and len(s["here"]["exits"]) > 1
    assert [p["room"] for p in s["path"]] == ["lobby", rid]


def test_view_explore_without_the_viewer(m, monkeypatch, capsys):
    monkeypatch.setenv("ADHOC_MATTER", str(m.root))
    ctx, senders = emails(m)
    person = sorted(senders)[0]
    cli.view(["explore", "new", "t", "person:" + person, "--title", "T", "--about", "person:" + person, "a start"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["map"] == "t" and "isn't running" in out["note"]
    cli.view(["explore", "add", "t", "question:Who?", "--from", "lobby", "--no-graph", "--no-show"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["room"].startswith("q-") and "note" not in out
    cli.view(["explore", "state", "t"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert out["rooms"] >= 3 and out["pane"] is None
    cli.view(["explore", "ls"])
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["title"] == "T"
