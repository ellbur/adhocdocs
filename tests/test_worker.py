"""The explore map's workers (worker.py, docs/WORKERS.md): Claude Haiku
looking for the documents that mention a person, started from the viewer.
The model is scripted here; everything else (the search, the screen, the
map, the audit log) is the real thing."""
import base64
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from adhocdocs import annotations, explore, privscreen, worker
from adhocdocs.ingest import ingest_paths
from adhocdocs.matter import Matter

CORPUS = Path(__file__).parent.parent / "corpus"
FILES = [CORPUS / "okafor-d" / "2026-03-09_RE_INV-2026-0347_past-due.eml",
         CORPUS / "muller-z" / "2026-03-09_RE_INV-2026-0347_past-due.eml",
         CORPUS / "kettering-t" / "2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml",
         CORPUS / "okafor-d" / "call-notes-bellwether-2026-03.txt"]
DANA = "person:dana.okafor@harrowgatefastener.example"


@pytest.fixture
def m(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))     # no saved key of the user's
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ADHOC_VIEW_SOCKET", str(tmp_path / "no-viewer.sock"))
    m = Matter.create(tmp_path / "m")
    ingest_paths(m, FILES, "x", "c")
    m = Matter(m.root)
    explore.new(m, "t", [DANA], title="The missing pallet", note="Who knew the pallet hadn't come")
    return m


def call(name, i, **inp):
    return NS(type="tool_use", id=f"tu{i}", name=name, input=inp)


class Script:
    """A stand-in for anthropic.Anthropic: each request gets the next turn. A
    turn is a list of blocks, or a function of the job's tool results so far."""
    def __init__(self, turns, during=None):
        self.turns, self.during, self.requests = list(turns), during or {}, []
        self.messages = self

    def __call__(self, **kw):
        return self

    def create(self, **kw):
        self.requests.append(kw)
        n = len(self.requests)
        if n in self.during:
            self.during[n]()
        blocks = self.turns.pop(0) if self.turns else [call("done", 99, summary="nothing more")]
        if callable(blocks):
            blocks = blocks(kw["messages"])
        return NS(content=blocks, stop_reason="tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn",
                  usage=NS(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0, cache_creation_input_tokens=0))


def text_of(req):
    """The text of a request's first message (the job's intro), however it was sent."""
    c = req["messages"][0]["content"]
    return c if isinstance(c, str) else "".join(b.get("text", "") for b in c if isinstance(b, dict))


def results(messages):
    """The last tool results the job sent back, parsed."""
    return [json.loads(b["content"]) for b in messages[-1]["content"] if b.get("type") == "tool_result"]


def run(m, monkeypatch, script, room=None, task="mentions", **kw):
    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", script)
    room = room or explore.find(explore.load(m, "t")[1], DANA)["room"]
    return room, worker.run(m, task, "t", room, ["The missing pallet"], **kw)


def first_id(messages):
    return results(messages)[0]["results"][0]["id"]


def test_a_worker_adds_what_it_finds_to_the_map(m, monkeypatch, capsys):
    script = Script([[call("search", 1, query="Okafor")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="asks her about the receipt",
                                        cluster="f1")],
                     [call("done", 3, summary="one document")]])
    room, w = run(m, monkeypatch, script)
    assert w["state"] == "done" and w["found"] == 1 and w["summary"] == "one document"
    assert w["searched"] == ["Okafor"] and w["cost_usd"] > 0
    header, rooms = explore.load(m, "t")
    r = rooms[room]
    # filed in a cluster: with nothing else next to her, the map's subject is the focus
    (c,) = explore.clusters_of(rooms, r)
    assert c["kind"] == "cluster" and c["title"] == "Dana Okafor · The missing pallet" and c["sub"] == "1 document"
    assert (c["room"], "mention them", False) in explore.adjacency(rooms)[room]
    (d,) = explore.cluster_docs(rooms, c)
    doc = rooms[d]
    assert doc["kind"] == "doc" and doc["note"] == "asks her about the receipt" and doc["by"] == worker.BY
    # from the document's room the cluster reads the other way; the lobby isn't cluttered with it
    assert (c["room"], "in", True) in explore.adjacency(rooms)[d]
    assert not any(x["to"] == "lobby" for x in c["exits"])
    # the model was told who, and what the map is about, and how the user got here, and the clusters
    first = script.requests[0]
    intro = text_of(first)
    assert "Dana Okafor" in intro and "The missing pallet" in intro and "pallet hadn't come" in intro
    assert "f1: The missing pallet (the map's subject)" in intro and "other: none of these" in intro
    assert first["tools"][2]["input_schema"]["properties"]["cluster"]["enum"] == ["f1", "other"]
    assert first["model"] == worker.MODEL and first["output_config"] == {"effort": "low"}
    # progress for the viewer, one JSON object a line
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [x["type"] for x in lines][0] == "start" and lines[-1]["type"] == "done"
    assert any(x.get("step") == "found" for x in lines)
    # every request is in the audit log
    from adhocdocs.audit import AuditLog, audit_dir
    assert sum(1 for e in AuditLog(audit_dir(m)).read() if e.get("source") == "worker") == 3
    # Claude sees it was done; the room still offers it, to look again (#109)
    s = explore.summary(header, rooms)
    assert s["work"][0]["state"] == "done" and s["work"][0]["found"] == 1
    assert explore.can_work(r, "mentions") and explore.worked(r, "mentions")


def test_searches_leave_out_headers_known_documents_and_the_screen(m, monkeypatch):
    seen = {}

    def look(msgs):
        seen["r"] = results(msgs)[0]
        return [call("done", 2, summary="-")]
    run(m, monkeypatch, Script([[call("search", 1, query="Okafor")], look]))
    r = seen["r"]
    # her own emails are on the map already (sent, received), or only name her in the headers
    assert r.get("on_the_map_already", 0) + r.get("only_in_headers", 0) >= 1
    ids = {x["id"] for x in r["results"]}
    assert ids and all(x["snippets"] for x in r["results"])
    # a document the user tagged privileged: counted, never shown
    job = worker.Job(m, "t", explore.find(explore.load(m, "t")[1], DANA)["room"])
    job.context()
    out = job.search("Okafor")
    held = job.docs[out["results"][0]["id"]].doc
    annotations.write(m, "user:u", {"op": "define-tag", "tag": privscreen.PRIVILEGED})
    annotations.write(m, "user:u", {"op": "tag", "tag": privscreen.PRIVILEGED, "target": {"doc": held}})
    job2 = worker.Job(Matter(m.root), "t", job.room)
    job2.context()
    out2 = job2.search("Okafor")
    assert out2["held_back_for_privilege"] == 1
    assert held not in {d.doc for d in job2.docs.values()}


def test_each_cluster_has_its_own_budget(m, monkeypatch):
    job = worker.Job(m, "t", explore.find(explore.load(m, "t")[1], DANA)["room"], limits=worker.Limits(other=1))
    job.context()
    out = job.search("Okafor OR Dana OR pallet OR invoice OR Harrowgate")
    ids = [x["id"] for x in out["results"]]
    assert len(ids) >= 2
    assert "recorded" in job.found(ids[0], "potluck list", cluster="other")
    assert "error" in job.found(ids[1], "birthday note", cluster="other")
    assert "recorded" in job.found(ids[1], "asks about the pallet", cluster="f1")
    assert "error" in job.found(ids[1], "asks about the pallet", cluster="f7")
    assert "error" in job.read("d999")


def test_claude_and_a_worker_change_the_map_at_once(m, monkeypatch):
    # Claude adds a question while the worker is between turns: both are kept
    def claude():
        explore.add(m, "t", "question:Who signed for it?", frm=DANA, graph=False)
    script = Script([[call("search", 1, query="Okafor")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="names her", cluster="f1")],
                     [call("done", 3, summary="-")]], during={2: claude, 3: claude})
    room, w = run(m, monkeypatch, script)
    rooms = explore.load(m, "t")[1]
    kinds = [rooms[x["to"]]["kind"] for x in rooms[room]["exits"]]
    assert "question" in kinds and w["found"] == 1


def test_a_stopped_worker_keeps_what_it_found(m, monkeypatch):
    def stop():
        raise worker.Stopped
    script = Script([[call("search", 1, query="Okafor")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="names her", cluster="f1")]],
                    during={3: stop})
    room, w = run(m, monkeypatch, script)
    assert w["state"] == "stopped" and w["found"] == 1
    r = explore.load(m, "t")[1][room]
    assert explore.can_work(r, "mentions")              # it can be started again


def test_no_key_says_so(m, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(RuntimeError, match="API key"):
        run(m, monkeypatch, Script([]))
    r = explore.find(explore.load(m, "t")[1], DANA)
    assert explore.work_of(r, "mentions") is None


def test_the_room_offers_a_worker_in_its_documents_cell(m):
    html = base64.b64decode(explore.render(*explore.load(m, "t"))["index.html"]).decode()
    room = explore.find(explore.load(m, "t")[1], DANA)["room"]
    sec = html[html.index(f'data-room="{room}"'):]
    sec = sec[:sec.index("</section>")]
    assert 'data-worker="mentions"' in sec and 'data-cell="documents"' in sec
    explore.set_work(m, "t", room, "mentions", state="done", found=2, at="2026-12-06T00:00:00+00:00")
    html = base64.b64decode(explore.render(*explore.load(m, "t"))["index.html"]).decode()
    sec = html[html.index(f'data-room="{room}"'):]
    sec = sec[:sec.index("</section>")]
    # done: it can look again (#109), and the "…" says when it last did
    assert 'data-worker="mentions"' in sec and 'data-worked="2026-12-06"' in sec and "An agent found 2 documents" in sec
    explore.set_work(m, "t", room, "mentions", state="running", since=explore._now())
    html = base64.b64decode(explore.render(*explore.load(m, "t"))["index.html"]).decode()
    sec = html[html.index(f'data-room="{room}"'):]
    assert 'data-worked' not in sec[:sec.index("</section>")]


def test_usage_totals_what_agents_used(m, monkeypatch):
    """The ☰ menu's Usage (usage.py): the agents' requests from the audit log, priced, and
    OpenCode's counted but not priced (the gateway doesn't record tokens)."""
    from adhocdocs import usage
    from adhocdocs.audit import AuditLog, audit_dir
    assert usage.summary(m) == {"rows": [], "cost_usd": None, "unpriced": 0}
    log = AuditLog(audit_dir(m))
    for i in range(2):
        log.append(source="worker", kind="model-request", model="claude-haiku-5-5",
                   tokens={"input": 50_000, "output": 10_000, "cache_read": 0, "cache_write": 0})
    log.append(source="gateway", kind="model-request", path="/v1/messages", status=200)
    log.append(source="worker", kind="tool-call")                     # not a model request
    s = usage.summary(m)
    agents, oc = s["rows"]
    assert agents["label"] == "Agents started in the viewer" and agents["requests"] == 2
    assert agents["tokens"]["input"] == 100_000 and agents["cost_usd"] == 0.02     # 2 × (0.005 + 0.005)
    assert oc["label"] == "OpenCode sessions" and oc["tokens"] is None and oc["cost_usd"] is None
    assert s["cost_usd"] == 0.02 and s["unpriced"] == 1
    page = usage.pane_html(m)
    assert "100,000" in page and "$0.02" in page and "not recorded" in page and "Claude Code" in page
    # a prompt over 100k tokens is priced at Haiku's second card, five times the first
    assert round(usage.cost("claude-haiku-5-5", {"input": 1_000_000, "output": 100_000}), 6) == 0.75
    assert round(usage.cost("claude-haiku-5-5", {"input": 60_000, "cache_read": 60_000}), 6) == round(60_000 * 0.5e-6 + 60_000 * 0.05e-6, 6)


def test_looking_again_finds_only_whats_new(m, monkeypatch, capsys):
    """A second look (#109): what the first found is on the map, so its searches leave it out;
    the agent is told it looked before, and the room counts both looks."""
    seen = {}

    def find_first(msgs):
        r = results(msgs)[0]["results"]
        seen["first"] = r[0]["title"]
        return [call("found", 2, id=r[0]["id"], how="names her", bears_on_map=True)]
    room, _ = run(m, monkeypatch, Script([[call("search", 1, query="Okafor")], find_first]))
    capsys.readouterr()
    # the matter gets more documents: one that names her
    ingest_paths(m, [CORPUS / "delacroix-m" / "2026-03-27_litigation-hold.eml"], "x", "c")
    m = Matter(m.root)

    def look_again(msgs):
        r = results(msgs)[0]
        seen["again"] = [x["title"] for x in r["results"]]
        seen["known"] = r.get("on_the_map_already", 0)
        return [call("found", 4, id=r["results"][0]["id"], how="names her too", bears_on_map=True)] if r["results"] else []
    script = Script([[call("search", 3, query="Okafor")], look_again])
    room, w = run(m, monkeypatch, script)
    assert seen["first"] not in seen["again"] and seen["known"] >= 1
    assert "looked before" in text_of(script.requests[0])
    found_again = 1 if seen["again"] else 0
    assert [t[:15] for t in seen["again"]] == ["LITIGATION HOLD"], seen
    assert w["state"] == "done" and w["found"] == 1 + found_again and w["found_last"] == found_again
    done = [json.loads(x) for x in capsys.readouterr().out.splitlines()][-1]
    assert done["type"] == "done" and done["before"] == 1 and done["found"] == found_again


# -- the other tasks: a document's related documents, and what bears on a question -------------------

def doc_named(m, query, name):
    from adhocdocs.search import Options, Searcher
    s = Searcher(m, Options())
    header, items = s.finish(*s.keyword(query))
    return next(it["loc"] for it in items if (it.get("doc") or {}).get("name") == name)


def test_a_documents_related_documents(m, monkeypatch):
    dock = doc_named(m, '"Dock 4 check"', "2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml")
    explore.add(m, "t", dock, frm=DANA)
    room = explore.find(explore.load(m, "t")[1], dock)["room"]
    seen = {}

    def look(msgs):
        seen["r"] = results(msgs)[0]
        return [call("found", 2, id=seen["r"]["results"][0]["id"], how="the same PO, from Harrowgate's side",
                     bears_on_map=True)]
    script = Script([[call("search", 1, query='"PO-BMS-26-0112"')], look, [call("done", 3, summary="-")]])
    monkeypatch.setattr(__import__("anthropic"), "Anthropic", script)
    w = worker.run(m, "related", "t", room, ["The missing pallet"])
    assert w["state"] == "done" and w["found"] == 1
    # it was given the document's own words, to find what identifies its events
    first = script.requests[0]
    intro = text_of(first)
    assert "<document>" in intro and "PO-BMS-26-0112" in intro and "same events" in intro
    assert "about the same events" in first["system"] and "same events" in first["tools"][2]["description"]
    # the document itself is never a result; hits in the headers count here (a PO number in a subject)
    assert "only_in_headers" not in seen["r"]
    job = worker.Job(Matter(m.root), "t", room, task="related")
    job.context()
    out = job.search('"PO-BMS-26-0112" OR "Dock 4"')
    assert out["results"] and dock.removeprefix("doc:") not in {job.docs[x["id"]].doc for x in out["results"]}
    rooms = explore.load(m, "t")[1]
    x = next(x for x in rooms[room]["exits"] if x.get("by") == worker.BY)
    assert x["rel"] == "same events" and rooms[x["to"]]["ref"] != dock
    assert (room, "same events", True) in explore.adjacency(rooms)[x["to"]]
    assert explore.summary(*explore.load(m, "t"))["work"][-1]["what"] == "documents about the same events"


def test_what_bears_on_a_question(m, monkeypatch):
    explore.add(m, "t", "question:Who signed for the pallet?", frm=DANA, graph=False,
                note="The carrier's receipt says TK")
    room = explore.find(explore.load(m, "t")[1], "question:Who signed for the pallet?")["room"]
    script = Script([[call("search", 1, query="signed OR TK")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="says who signed", bears_on_map=True)],
                     [call("done", 3, summary="-")]])
    monkeypatch.setattr(__import__("anthropic"), "Anthropic", script)
    w = worker.run(m, "bears", "t", room)
    assert w["found"] == 1
    intro = text_of(script.requests[0])
    assert "The question: Who signed for the pallet?" in intro and "receipt says TK" in intro
    rooms = explore.load(m, "t")[1]
    x = next(x for x in rooms[room]["exits"] if x.get("by") == worker.BY)
    assert x["rel"] == "bears on it"
    assert (room, "bears on", True) in explore.adjacency(rooms)[x["to"]]


def test_a_task_is_for_its_own_rooms(m, monkeypatch):
    monkeypatch.setattr(__import__("anthropic"), "Anthropic", Script([]))
    room = explore.find(explore.load(m, "t")[1], DANA)["room"]
    with pytest.raises(explore.ExploreError, match="no doc room"):
        worker.run(m, "related", "t", room)
    with pytest.raises(ValueError, match="the tasks are"):
        worker.run(m, "dates", "t", room)


def test_a_privileged_document_isnt_read(m, monkeypatch):
    dock = doc_named(m, '"Dock 4 check"', "2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml")
    explore.add(m, "t", dock, frm=DANA)
    annotations.write(m, "user:u", {"op": "define-tag", "tag": privscreen.PRIVILEGED})
    annotations.write(m, "user:u", {"op": "tag", "tag": privscreen.PRIVILEGED, "target": {"doc": dock.removeprefix("doc:")}})
    room = explore.find(explore.load(m, "t")[1], dock)["room"]
    job = worker.Job(Matter(m.root), "t", room, task="related")
    with pytest.raises(explore.ExploreError, match="privilege"):
        job.context()


def test_each_rooms_cell_offers_its_own_task(m):
    dock = doc_named(m, '"Dock 4 check"', "2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml")
    explore.add(m, "t", dock, frm=DANA)
    explore.add(m, "t", "question:Who signed for the pallet?", frm=DANA, graph=False)
    header, rooms = explore.load(m, "t")
    html = base64.b64decode(explore.render(header, rooms)["index.html"]).decode()

    def section(ref):
        rid = explore.find(rooms, ref)["room"]
        sec = html[html.index(f'data-room="{rid}"'):]
        return sec[:sec.index("</section>")]
    d, q, p = section(dock), section("question:Who signed for the pallet?"), section(DANA)
    assert 'data-worker="related"' in d and 'data-work-what="documents about the same events as “' in d
    assert 'data-worker="bears"' in q and 'data-work-one="document that bears on “Who signed for the pallet?”"' in q
    assert 'data-worker="mentions"' in p and 'data-work-what="documents that mention Dana Okafor"' in p


def test_what_touches_a_focus_comes_first_and_says_so(m, monkeypatch):
    # a search next to Dana: what it finds is "about" it, and listed before the rest
    explore.add(m, "t", 'search:"Q-3"', frm=DANA, graph=False)
    job = worker.Job(m, "t", explore.find(explore.load(m, "t")[1], DANA)["room"])
    intro = job.context()
    assert 'f1: Search: "Q-3"\n' in intro and "for each focus" in intro
    out = job.search('"Dock 4"')
    abouts = [bool(x.get("about")) for x in out["results"]]
    assert True in abouts and False in abouts
    assert abouts == sorted(abouts, reverse=True)
    x = next(x for x in out["results"] if x.get("about"))
    assert x["about"] == ["f1"]


def test_a_persons_room_draws_its_clusters_as_groups(m, monkeypatch):
    explore.add(m, "t", "question:Who signed for the pallet?", frm=DANA, graph=False)
    room = explore.find(explore.load(m, "t")[1], DANA)["room"]
    job = worker.Job(m, "t", room)
    job.context()
    ids = [x["id"] for x in job.search('"Dock 4"')["results"]]
    assert len(ids) == 2                 # the test matter is small: her own two emails are next to her already
    for i, c in zip(ids, ["f1", "other"]):
        assert "recorded" in job.found(i, "names her", cluster=c)
    job.apply()
    header, rooms = explore.load(m, "t")
    q = explore.find(rooms, "question:Who signed for the pallet?")
    focus, other = explore.clusters_of(rooms, rooms[room])
    assert focus["focus"] == q["room"] and other["focus"] is None
    assert len(explore.cluster_docs(rooms, focus)) == 1 and len(explore.cluster_docs(rooms, other)) == 1
    # the question's room leads to its cluster, "about it"
    assert (focus["room"], "about it", True) in explore.adjacency(rooms)[q["room"]]
    html = base64.b64decode(explore.render(header, rooms)["index.html"]).decode()
    sec = html[html.index(f'id="room-{room}"'):]
    sec = sec[:sec.index("</section>")]
    # a heading for each group, leading to the cluster's room; the documents in their group
    assert f'class="ghead" data-cell="documents" data-group="{focus["room"]}" data-total="1" href="#room-{focus["room"]}"' in sec
    assert 'data-group="here"' in sec and ">Other <span>1</span>" in sec
    assert sec.count(f'data-group="{focus["room"]}"') == 1 + 1
    # the clusters aren't drawn as topics as well
    assert f'class="gn k-cluster' not in sec
    # the cluster's own room: its documents, its person and its question
    csec = html[html.index(f'id="room-{focus["room"]}"'):]
    csec = csec[:csec.index("</section>")]
    assert csec.count('class="gn k-doc') == 1 and f'href="#room-{room}"' in csec and f'href="#room-{q["room"]}"' in csec
    # a second look leaves out what the first filed
    job2 = worker.Job(m, "t", room)
    job2.context()
    filed = {job.docs[i].doc for i in ids}
    assert filed <= job2.known


def dock_doc(m):
    return doc_named(m, '"Dock 4 check"', "2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml")


def dock_room(m):
    dock = dock_doc(m)
    explore.add(m, "t", dock, frm=DANA)
    return explore.find(explore.load(m, "t")[1], dock)["room"]


def test_the_documents_near_a_date(m):
    from datetime import date
    near = worker.near_docs(m, date(2026, 2, 21), date(2026, 2, 27))
    dock = dock_doc(m).removeprefix("doc:")
    # dated in March, but it says "on 2/24": a day without a year, read against its own date
    assert dock in near and any(x["form"] == "2/24" for x in near[dock])
    assert not worker.near_docs(m, date(2025, 6, 1), date(2025, 6, 3))
    # an undated document's "3/9" is read in the window's year
    notes = doc_named(m, "Zoe", "call-notes-bellwether-2026-03.txt").removeprefix("doc:")
    assert "3/9" in [x["form"] for x in worker.near_docs(m, date(2026, 3, 8), date(2026, 3, 10))[notes]]


def test_a_date_on_a_timeline_is_offered_to_a_worker(m):
    room = dock_room(m)
    header, rooms = explore.load(m, "t")
    html = base64.b64decode(explore.render(header, rooms)["index.html"]).decode()
    sec = html[html.index(f'id="room-{room}"'):]
    sec = sec[:sec.index("</section>")]
    assert 'class="gtick' in sec and 'data-worker="near"' in sec and 'data-until="' in sec
    # its Documents "…" is still for the documents about the same events
    assert 'data-worker="related"' in sec


def test_what_happened_around_a_date(m, monkeypatch):
    room = dock_room(m)
    script = Script([[call("search", 1, query="")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="the dock's own account", cluster="f1")],
                     [call("done", 3, summary="-")]])
    room, w = run(m, monkeypatch, script, room=room, task="near", date="2026-03-09")
    first = script.requests[0]
    intro = text_of(first)
    assert "The date: Mar 9, 2026" in intro and "f1: RE: Dock 4 check" in intro and "whose timeline" in intro
    assert "other: none of these: what else happened then" in intro
    # the listing: only documents from around the date, each saying where it mentions it
    listed = json.loads(script.requests[1]["messages"][2]["content"][0]["content"])
    assert listed["results"] and all(x.get("mentions") or "2026-03-06" <= x["date"] <= "2026-03-12"
                                     for x in listed["results"])
    header, rooms = explore.load(m, "t")
    r = rooms[room]
    w = r["work"]["near:2026-03-09"]          # each day its own record, so days can be looked at at once (#136)
    assert w["date"] == "2026-03-09" and w["found"] == 1
    assert "An agent found 1 document near Mar 9, 2026" in explore._work_line(r)
    assert explore.summary(header, rooms)["work"][0]["what"] == "documents near Mar 9, 2026"
    (c,) = explore.clusters_of(rooms, r)
    assert c["when"] == "2026-03-09" and c["focus"] == room and "near Mar 9, 2026 · this" in c["title"]
    html = base64.b64decode(explore.render(header, rooms)["index.html"]).decode()
    sec = html[html.index(f'id="room-{room}"'):]
    assert ">Mar 9 · This document <span>1</span>" in sec[:sec.index("</section>")]


def test_near_needs_a_date(m):
    with pytest.raises(ValueError):
        worker.run(m, "near", "t", DANA)


# -- a name looked up, for its card (#135) ---------------------------------------------------------

def call_lookup(m, monkeypatch, script, entity, doc=None, user="user:u"):
    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", script)
    return worker.lookup(m, entity, doc, user)


def test_a_name_looked_up_gets_a_summary_and_its_evidence(m, monkeypatch, capsys):
    (ev,) = annotations.write(m, "user:u", {"op": "define-entity", "name": "Tom Kettering", "kind": "person",
                                            "aliases": ["Kettering"]})
    eid = ev["entity"]
    notes = None
    got = {}
    script = Script([[call("search", 1, query="Kettering")],
                     lambda msgs: [call("read", 2, id=first_id(msgs))],
                     lambda msgs: (got.update(read=results(msgs)[0]),
                                   [call("found", 3, id="d1", how="signs as receiving supervisor")])[1],
                     [call("done", 4, summary='He wrote "I was offsite at a training session all that afternoon"')],          # a typed quotation: refused
                     lambda msgs: (got.update(refused=results(msgs)[0]), [call("done", 5, summary="Bellwether's receiving supervisor at Dock 4; appears to have been offsite.")])[1]])
    w = call_lookup(m, monkeypatch, script, eid, doc=notes)
    assert w["state"] == "done" and w["written"]
    intro = text_of(script.requests[0])
    assert "The name: Tom Kettering (person)" in intro and "Also written: Kettering" in intro
    assert script.requests[0]["tools"][2]["input_schema"]["required"] == ["id", "how"]     # no map, no cluster
    # read gives the document's words, not its text's hash
    assert "sha256:" not in got["read"]["text"] and "Kettering" in got["read"]["text"]
    assert "own words" in got["refused"]["error"]
    e = annotations.Annotations.load(m).entities[eid]
    assert e["summary"].startswith("Bellwether's receiving supervisor") and e["set_by"]["summary"] == "claude"
    assert e["looked_up"]["agent"] == "haiku" and e["looked_up"]["by"] == "user:u"
    assert len(e["see"]) == 1 and e["see"][0]["quote"]["exact"]             # a passage, checkable
    assert e["by"] == "user:u"                                                  # the user's entity still
    # the user's own summary is theirs: the agent's goes in the recap
    annotations.write(m, "user:u", {"op": "edit-entity", "entity": eid, "summary": "Receiving supervisor."})
    script = Script([[call("done", 1, summary="Looked again: the receiving supervisor.")]])
    call_lookup(m, monkeypatch, script, eid)
    e = annotations.Annotations.load(m).entities[eid]
    assert e["summary"] == "Receiving supervisor." and e["recap"] == "Looked again: the receiving supervisor."
    assert "looked it up before" in text_of(script.requests[0])


def test_a_lookup_needs_an_entity_and_isnt_a_map_task(m):
    with pytest.raises(ValueError):
        worker.lookup(m, "e_nothing")
    with pytest.raises(ValueError):
        worker.run(m, "lookup", "t", DANA)


# -- a passage checked: does anything say otherwise? (#135) ---------------------------------------

def test_a_passage_is_checked_against_the_rest_of_the_matter(m, monkeypatch, capsys):
    import anthropic
    notes = doc_named(m, "ETA", "call-notes-bellwether-2026-03.txt").removeprefix("doc:")
    st = m.state
    layer = st.primary_layer(st.documents[notes])
    text = m.objects.get_text(layer.text)
    a = text.index("the shipment was never received")
    b = a + len("the shipment was never received.")
    got = {}
    script = Script([[call("search", 1, query='"never received"')],
                     lambda msgs: (got.update(search=results(msgs)[0]),
                                   [call("found", 2, id="d1", stance="maybe", how="x", where="x")])[1],
                     lambda msgs: (got.update(bad=results(msgs)[0]),
                                   [call("found", 3, id="d1", stance="agrees", how="Zoë's reply of 9 Mar says it never came",
                                         where="the shipment was never received")])[1],
                     [call("done", 4, summary="Her reply says so; nothing here says otherwise.")]])
    script.beta = NS(messages=script)
    monkeypatch.setattr(anthropic, "Anthropic", script)
    w = worker.otherwise(m, notes, [a, b], user="user:u")
    assert w["state"] == "done"
    req = script.requests[0]
    assert req["model"] == worker.SONNET and req["fallbacks"] == "default"
    assert req["tools"][2]["input_schema"]["required"] == ["id", "stance", "how", "where"]
    intro = text_of(req)
    assert "The passage the lawyer selected:\nthe shipment was never received." in intro and "[the passage]" in intro
    # the passage's own document is left out; a reply that only quotes it is marked
    hit = got["search"]["results"][0]
    assert hit["quotes_it"] is True and notes not in json.dumps(got["search"])
    assert "disagrees, agrees or adds" in got["bad"]["error"]
    # kept for the viewer and Claude, with the place in each document that shows it
    rec = json.loads(next((m.workspace / worker.CHECKS).glob("*.json")).read_text(encoding="utf-8"))
    assert rec["doc"] == notes and rec["select"] == {"char": [a, b]} and rec["passage"] == text[a:b]
    (f,) = rec["finds"]
    assert f["stance"] == "agrees" and f["quotes_it"] and f["how"].startswith("Zoë's reply")
    at = f["loc"]
    src = m.objects.get_text(st.layer(at["layer"]).text)
    assert src[at["select"]["char"][0]:at["select"]["char"][1]].startswith("the shipment was never received")
    assert rec["summary"].startswith("Her reply") and rec["requested_by"] == "user:u" and rec["model"] == worker.SONNET
    evs = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert any(e["type"] == "check" and e["check"] == rec["check"] for e in evs)


def test_a_check_needs_a_passage_and_a_readable_document(m, monkeypatch):
    import anthropic
    notes = doc_named(m, "ETA", "call-notes-bellwether-2026-03.txt").removeprefix("doc:")
    script = Script([])
    script.beta = NS(messages=script)
    monkeypatch.setattr(anthropic, "Anthropic", script)
    with pytest.raises(ValueError, match="passage"):
        worker.otherwise(m, notes, [10, 10])
    annotations.write(m, "user:u", {"op": "define-tag", "tag": privscreen.PRIVILEGED})
    annotations.write(m, "user:u", {"op": "tag", "tag": privscreen.PRIVILEGED, "target": {"doc": notes}})
    with pytest.raises(ValueError, match="privilege"):
        worker.otherwise(Matter(m.root), notes, [0, 20])
    assert not script.requests


# -- what to file under an issue, suggested (#135) ------------------------------------------------

def test_an_issue_gets_suggestions_the_user_takes_or_leaves(m, monkeypatch, capsys):
    import anthropic
    from adhocdocs import suggest
    w = lambda ev: annotations.write(m, "user:u", ev)[0]
    tom = w({"op": "define-entity", "name": "Tom Kettering", "kind": "person", "summary": "receiving supervisor"})["entity"]
    dana = w({"op": "define-entity", "name": "Dana Okafor", "kind": "person"})["entity"]
    gone = w({"op": "define-entity", "name": "Turned Down", "kind": "person"})["entity"]
    ln = w({"op": "define-link", "from": tom, "rel": "emailed", "to": dana, "summary": "the Dock 4 check"})["link"]
    w({"op": "define-facet", "facet": "delivery", "description": "Were the goods delivered?"})
    w({"op": "file", "facet": "delivery", "item": {"entity": dana}})
    sent = {}
    def answer(msgs):
        prompt = msgs[0]["content"]
        sent["prompt"] = prompt
        ids = {line.split(" ", 1)[1].split(" ", 1)[1].split(" (")[0].split(" —")[0]: line.split(" ")[0]
               for line in prompt.splitlines() if line[:1] == "i" and line[1:2].isdigit()}
        return [call("suggest", 1, note="", suggestions=[
            {"item": ids["Tom Kettering emailed Dana Okafor"], "tier": "related", "why": "the Dock 4 check"},
            {"item": ids["Tom Kettering"], "tier": "central", "why": "signed for it, he says not"},
            {"item": ids["Tom Kettering"], "tier": "central", "why": "twice"},            # once is enough
            {"item": "i99", "tier": "central", "why": "made up"}])]                       # not listed: dropped
    script = Script([answer])
    script.beta = NS(messages=script)
    monkeypatch.setattr(anthropic, "Anthropic", script)
    out = suggest.run(m, "delivery", skip=[f"entity:{gone}"])
    p = sent["prompt"]
    assert "The issue: delivery (Were the goods delivered?)" in p
    assert "Already filed under it:\n[entity] Dana Okafor (person)" in p
    assert "Turned Down" not in p                                    # turned down: not offered again
    assert "Dana Okafor (person) —" not in p.split("Not filed under it")[1].split("emailed")[0]
    assert script.requests[0]["model"] == suggest.MODEL and script.requests[0]["fallbacks"] == "default"
    # central first, whatever order the agent gave them in
    assert [(s["key"], s["tier"]) for s in out["suggestions"]] == [(f"entity:{tom}", "central"), (f"link:{ln}", "related")]
    assert script.requests[0]["tools"][0]["input_schema"]["properties"]["suggestions"]["items"]["properties"]["tier"]["enum"] == ["central", "related"]
    assert out["suggestions"][0]["item"] == {"entity": tom} and out["suggestions"][0]["why"] == "signed for it, he says not"
    kept = json.loads(suggest.path(m, "delivery").read_text(encoding="utf-8"))
    assert kept["facet"] == "delivery" and len(kept["suggestions"]) == 2 and kept["cost_usd"] > 0
    # nothing is filed until the user takes a suggestion
    assert list(annotations.Annotations.load(m).filed["delivery"]) == [f"entity:{dana}"]
    evs = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert evs[0]["type"] == "start" and evs[-1]["type"] == "done" and len(evs[-1]["suggestions"]) == 2


def test_suggestions_need_an_issue_and_are_kept_by_its_name(m):
    from adhocdocs import suggest
    with pytest.raises(ValueError, match="no issue"):
        suggest.run(m, "nothing")
    assert suggest.key("delivery") == "b4af39d5b65a1484"              # the viewer's too (protocol.rs)
    assert suggest.key("Notice / timing") != suggest.key("notice / timing")


def test_a_check_dug_deeper_adds_to_itself(m, monkeypatch):
    import anthropic
    notes = doc_named(m, "ETA", "call-notes-bellwether-2026-03.txt").removeprefix("doc:")
    st = m.state
    text = m.objects.get_text(st.primary_layer(st.documents[notes]).text)
    a = text.index("the shipment was never received")
    chars = [a, a + len("the shipment was never received.")]
    first = Script([[call("search", 1, query='"never received"')],
                    lambda msgs: [call("read", 2, id="d1")],
                    [call("found", 3, id="d1", stance="agrees", how="her reply says so", where="the shipment was never received")],
                    [call("done", 4, summary="Her reply says so. I searched once.")]])
    first.beta = NS(messages=first)
    monkeypatch.setattr(anthropic, "Anthropic", first)
    c = worker.otherwise(m, notes, chars, user="user:u")["check"]
    rec = json.loads((m.workspace / worker.CHECKS / f"{c}.json").read_text(encoding="utf-8"))
    assert rec["rounds"] == 1 and len(rec["read"]) == 1 and rec["searched"] == ['"never received"']
    got = {}
    def other(msgs):
        rs = results(msgs)[0]["results"]
        got["again"] = next(r["id"] for r in rs if r["title"] == rec["finds"][0]["title"])
        got["new"] = next(r["id"] for r in rs if r["title"] != rec["finds"][0]["title"])
        return [call("found", 6, id=got["again"], stance="agrees", how="again", where="x")]
    deeper = Script([[call("search", 5, query="pallet OR Dock")],
                     other,
                     lambda msgs: (got.update(refused=results(msgs)[0]),
                                   [call("found", 7, id=got["new"], stance="adds", how="something new", where="x")])[1],
                     [call("done", 8, summary="Both rounds together: her reply, and one more.")]])
    deeper.beta = NS(messages=deeper)
    monkeypatch.setattr(anthropic, "Anthropic", deeper)
    assert worker.otherwise(m, notes, chars, user="user:u", deeper=c)["check"] == c
    intro = text_of(deeper.requests[0])
    assert "dig deeper" in intro and 'It searched: "never received".' in intro and "[agrees]" in intro and "her reply says so" in intro
    assert "found that one already" in got["refused"]["error"]
    rec2 = json.loads((m.workspace / worker.CHECKS / f"{c}.json").read_text(encoding="utf-8"))
    assert rec2["rounds"] == 2 and rec2["searched"] == ['"never received"', "pallet OR Dock"]
    assert [(f["stance"], f["round"] if "round" in f else 1) for f in rec2["finds"]] == [("agrees", 1), ("adds", 2)]
    assert rec2["summary"].startswith("Both rounds") and rec2["cost_usd"] > rec["cost_usd"] and rec2["first_at"] == rec["at"]
    assert len(list((m.workspace / worker.CHECKS).glob("*.json"))) == 1
    # another passage's check can't be dug deeper from here
    with pytest.raises(ValueError, match="another passage"):
        worker.otherwise(m, notes, [chars[0], chars[1] - 1], deeper=c)


def test_agents_search_by_words_and_meaning_where_the_matter_can(m, monkeypatch):
    from adhocdocs import index as ix
    called = []
    class S:
        m = None
        def hybrid(self, q): called.append("hybrid"); return {}, []
        def keyword(self, q): called.append("keyword"); return {}, []
    s = S(); s.m = m
    worker.Job.ranked(s, "who told Dana it was missing")
    assert called == ["keyword"]                     # no meaning index: keyword search, no model to load
    monkeypatch.setattr(ix, "open_index", lambda m, name, create=True: NS(indexed=lambda: {"t1"}))
    worker.Job.ranked(s, "who told Dana it was missing")
    assert called == ["keyword", "hybrid"]
    # the agents are told so: plain words, ranked
    defs = worker.tools(worker.TASKS["otherwise"])
    assert "by words and meaning" in defs[0]["description"] and "best first" in defs[0]["description"]
    assert "near" in worker.TASKS and "Keyword search" in worker.tools(worker.TASKS["near"], ["f1", "other"])[0]["description"]


def test_each_turn_reads_the_turns_before_it_from_the_prompt_cache(m, monkeypatch):
    marks = lambda req: [(i, j) for i, msg in enumerate(req["messages"]) if isinstance(msg["content"], list)
                         for j, b in enumerate(msg["content"]) if isinstance(b, dict) and "cache_control" in b]
    script = Script([[call("search", 1, query="Dana")],
                     [call("search", 2, query="Okafor")],
                     [call("done", 3, summary="done")]])
    run(m, monkeypatch, script)
    for n, req in enumerate(script.requests):
        last = len(req["messages"]) - 1
        assert marks(req) == [(last, len(req["messages"][last]["content"]) - 1)], n     # one mark, at the end
    assert isinstance(script.requests[0]["messages"][0]["content"], list)          # the first: text, marked
    # the job's own conversation isn't marked: the mark moves each turn rather than piling up
    assert all("cache_control" not in b for msg in script.requests[-1]["messages"][:-1]
               if isinstance(msg["content"], list) for b in msg["content"] if isinstance(b, dict))
