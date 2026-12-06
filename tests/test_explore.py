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
    explore.new(m, "t", ["person:" + person])
    _, rooms = explore.load(m, "t")
    anchor = rooms[rooms["lobby"]["exits"][0]["to"]]
    docs = [x["to"] for x in anchor["exits"] if rooms[x["to"]]["kind"] == "doc"]
    assert len(docs) > 3
    doc = html_of(m, "t")
    # every room is in the page, for the viewer to show one at a time
    assert 'data-rooms data-map="t" data-start="lobby"' in doc
    assert doc.count(f'data-room="{anchor["room"]}"') == 1
    here = room_html(doc, anchor["room"])
    # with its neighbours, both ways, for the viewer to find the user's earlier rooms two steps away
    adj = re.search(r'data-adj="([^"]*)"', here).group(1).split()
    assert "lobby" in adj and set(docs) <= set(adj) and len(adj) == len(set(adj))
    assert '<div class="gin">' in here
    nodes = re.findall(r'<a class="gn ([^"]*)" href="#room-([^"]+)" data-cell="([a-z]+)"', here)
    # its own exits, each by its cell: the viewer lays them out (for the way the user came), drawing
    # as many as fit where the cell goes and "+N more" for the rest
    assert sorted(rid for cls, rid, cell in nodes if cell == "documents") == sorted(docs)
    assert all(("k-doc" in cls) == (cell == "documents") for cls, rid, cell in nodes)
    assert 'data-rel="' in here and 'data-weight="' in here and "<line " not in here
    # a cell with more than the fewest a place holds has its own view: every node of it, as a grid
    rest = room_html(doc, anchor["room"] + "--documents")
    assert f'data-of="{anchor["room"]}"' in rest and rest.count(" k-doc") == len(docs)
    # where the user came from stays a neighbour: the start is drawn like any other room
    assert any(rid == "lobby" for _, rid, _ in nodes)
    # from the lobby, the anchor's exits are two steps away: not drawn at all
    lobby = room_html(doc, "lobby")
    assert re.findall(r'<a class="gn [^"]*" href="#room-([^"]+)" data-cell', lobby) == [anchor["room"]]
    assert "elsewhere" not in lobby and "gask" not in lobby


def test_a_cells_dots_ask_for_more_of_it(m, monkeypatch):
    ctx, senders = emails(m)
    person = max(senders, key=lambda a: len(senders[a]["sent"]) + len(senders[a]["received"]))
    monkeypatch.setattr(explore, "EXITS_FILLED", 2)
    explore.new(m, "t", ["person:" + person])
    _, rooms = explore.load(m, "t")
    anchor = rooms[rooms["lobby"]["exits"][0]["to"]]
    # the matter had more than were taken: counted per cell, and a "…" in that cell to select
    left = anchor["more"]
    assert left and sum(left.values()) > 0
    here = room_html(html_of(m, "t"), anchor["room"])
    for side in left:
        assert f'data-more="{explore.CELL[side].lower()}"' in here
    # a room not explored yet has a "…" in each cell it could fill: nothing has been looked for
    unexplored = next(rooms[x["to"]] for x in anchor["exits"] if not rooms[x["to"]]["explored"])
    there = room_html(html_of(m, "t"), unexplored["room"])
    assert there.count('class="gn gask"') == len(explore.UNEXPLORED[unexplored["kind"]])
    # selected, it is what "this" means
    side = next(iter(left))
    cell = explore.CELL[side].lower()
    s = explore.summary(*explore.load(m, "t"), {"room": anchor["room"], "more": cell})
    assert s["this"]["more"] == cell and s["this"]["in_matter"] == left[side]
    assert s["this"]["how"] == f"view explore more t {anchor['room']} {cell}"
    # and `more` takes the next of that cell from the matter
    r = explore.more(m, "t", anchor["room"], cell, limit=1)
    assert r["exits_added"] == 1 and r["left_in_matter"] == left[side] - 1
    _, rooms = explore.load(m, "t")
    assert {k: v for k, v in rooms[anchor["room"]]["more"].items() if k != side} == \
           {k: v for k, v in left.items() if k != side}
    with pytest.raises(explore.ExploreError):
        explore.more(m, "t", anchor["room"], "colours")


def test_node_labels_are_short(m):
    r = {"kind": "doc", "title": "RE: Re: INV-2026/0347 past due", "sub": "email · 2026-03-09 · from Zoë · muller-z"}
    assert explore._label(r) == "INV-2026/0347 past due" and explore._short(r) == "Mar 9, 2026"
    assert explore._label({**r, "title": "FW: the demand"}) == "the demand"
    # a relation reads the right way from either end
    assert explore.inverse("sent") == "from" and explore.inverse("reply") == "replied to"
    assert explore.inverse("names it ×3") == "named ×3"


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


def test_a_documents_room_has_its_dates_on_a_timeline(m):
    ctx, senders = emails(m)
    person = sorted(senders)[0]
    email = senders[person]["sent"][0]
    explore.new(m, "t", ["doc:" + email, "person:" + person])
    _, rooms = explore.load(m, "t")
    d = explore.find(rooms, "doc:" + email)
    # its own date, and the dates written in it, each with its words
    own = [x for x in d["dates"] if x.get("own")]
    assert len(own) == 1 and own[0]["what"] == "sent"
    assert all(x.get("loc", "").startswith("doc:") for x in d["dates"] if not x.get("own"))
    here = room_html(html_of(m, "t"), d["room"])
    assert '<div class="gtl"' in here and 'class="gtick own' in here
    # people have no timeline: their dates are their documents'
    p = explore.find(rooms, "person:" + person)
    assert '<div class="gtl"' not in room_html(html_of(m, "t"), p["room"])
    with pytest.raises(explore.ExploreError, match="no timeline"):
        explore.add_date(m, "t", p["room"], "2026-03-02", "x")
    # Claude can add a date it found (an issue's, or one a document implies)
    explore.add_date(m, "t", d["room"], "2026-03-02", "the delivery Harrowgate claims", until="2026-03-03")
    _, rooms = explore.load(m, "t")
    mine = [x for x in explore.find(rooms, d["room"])["dates"] if x["by"] == "claude"]
    assert mine == [{"date": "2026-03-02", "until": "2026-03-03", "what": "the delivery Harrowgate claims", "by": "claude"}]
    assert 'class="gspan claude"' in room_html(html_of(m, "t"), d["room"])
    with pytest.raises(explore.ExploreError, match="not a date"):
        explore.add_date(m, "t", d["room"], "March 2", "x")
    # filling it again keeps Claude's dates
    explore.fill(explore.Ctx(m), rooms, explore.find(rooms, d["room"]))
    assert any(x["by"] == "claude" for x in explore.find(rooms, d["room"])["dates"])
    # a selected date is what "this" means
    s = explore.summary(*explore.load(m, "t"), {"room": d["room"], "date": {"date": "2026-03-02", "what": "x"}})
    assert s["this"]["date"] == "2026-03-02" and s["this"]["how"].startswith("analyze around 2026-03-02")


def test_an_issues_timeline_waits_for_claude():
    lobby = {"room": "lobby", "kind": "lobby", "ref": "lobby", "title": "T", "explored": True,
             "exits": [{"to": "i", "rel": None, "by": "claude"}]}
    issue = {"room": "i", "kind": "issue", "ref": "issue:delivery", "title": "Delivery", "explored": True, "exits": []}
    page = lambda rooms: base64.b64decode(explore.render({"map": "x"}, rooms)["index.html"]).decode()
    # the matter doesn't date an issue: its dates cell is a "…" to ask Claude for them
    here = room_html(page({"lobby": lobby, "i": issue}), "i")
    assert '<div class="gtl"' in here and 'data-more="dates"' in here and "gtick" not in here
    # once Claude has found its dates, they are its timeline
    issue["dates"] = [{"date": "2026-03-02", "what": "the delivery Harrowgate claims", "by": "claude"},
                      {"date": "2026-03-09", "what": "Bellwether says it never came", "by": "claude"}]
    here = room_html(page({"lobby": lobby, "i": issue}), "i")
    assert here.count('class="gtick claude"') == 2 and 'data-more="dates"' not in here


def test_a_timeline_breaks_at_gaps_each_piece_its_own_scale():
    from datetime import date, timedelta
    march = [date(2026, 3, d) for d in (2, 3, 5, 9, 12, 13)]
    old = [date(2019, 6, 1)]
    X, spans, breaks = explore._scale(old + march, 0, 400)
    # the years between are a break, not 2400 days of axis
    assert len(spans) == 2 and len(breaks) == 1 and breaks[0][1] == (date(2026, 3, 2) - date(2019, 6, 1)).days
    # the crowded piece gets most of the width, and its days spread over it
    (_, _, a0, a1), (_, _, b0, b1) = spans
    assert b1 - b0 > 3 * (a1 - a0)
    assert X(date(2026, 3, 13)) - X(date(2026, 3, 2)) > 200
    assert X(old[0]) < X(march[0]) < X(march[-1])
    # evenly spread dates aren't cut up
    weekly = [date(2026, 1, 1) + timedelta(days=7 * i) for i in range(20)]
    assert len(explore._scale(weekly, 0, 400)[1]) == 1
    # at most four pieces
    scattered = [date(2000 + 3 * i, 1, 1) for i in range(8)] + march
    assert len(explore._pieces(sorted(scattered))) <= explore.PIECES
