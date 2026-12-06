"""The explore map's workers (worker.py, docs/WORKERS.md): Claude Haiku
looking for the documents that mention a person, started from the viewer.
The model is scripted here; everything else (the search, the screen, the
map, the audit log) is the real thing."""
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


def results(messages):
    """The last tool results the job sent back, parsed."""
    return [json.loads(b["content"]) for b in messages[-1]["content"] if b.get("type") == "tool_result"]


def run(m, monkeypatch, script):
    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", script)
    room = explore.find(explore.load(m, "t")[1], DANA)["room"]
    return room, worker.run(m, "mentions", "t", room, ["The missing pallet"])


def first_id(messages):
    return results(messages)[0]["results"][0]["id"]


def test_a_worker_adds_what_it_finds_to_the_map(m, monkeypatch, capsys):
    script = Script([[call("search", 1, query="Okafor")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="asks her about the receipt",
                                        bears_on_map=True)],
                     [call("done", 3, summary="one document")]])
    room, w = run(m, monkeypatch, script)
    assert w["state"] == "done" and w["found"] == 1 and w["summary"] == "one document"
    assert w["searched"] == ["Okafor"] and w["cost_usd"] > 0
    header, rooms = explore.load(m, "t")
    r = rooms[room]
    x = next(x for x in r["exits"] if x.get("by") == worker.BY)
    doc = rooms[x["to"]]
    assert x["rel"] == "names them" and doc["kind"] == "doc"
    assert doc["note"] == "asks her about the receipt" and doc["by"] == worker.BY
    # from the document's room the relation reads the other way
    assert (room, "named", True) in explore.adjacency(rooms)[doc["room"]]
    # the model was told who, and what the map is about, and how the user got here
    first = script.requests[0]
    intro = first["messages"][0]["content"]
    assert "Dana Okafor" in intro and "The missing pallet" in intro and "pallet hadn't come" in intro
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


def test_unrelated_mentions_are_capped(m, monkeypatch):
    job = worker.Job(m, "t", explore.find(explore.load(m, "t")[1], DANA)["room"], limits=worker.Limits(aside=1))
    job.context()
    out = job.search("Okafor OR Dana OR pallet OR invoice OR Harrowgate")
    ids = [x["id"] for x in out["results"]]
    assert len(ids) >= 2
    assert "recorded" in job.found(ids[0], "potluck list", relevant=False)
    assert "error" in job.found(ids[1], "birthday note", relevant=False)
    assert "recorded" in job.found(ids[1], "asks about the pallet", relevant=True)
    assert "error" in job.read("d999")


def test_claude_and_a_worker_change_the_map_at_once(m, monkeypatch):
    # Claude adds a question while the worker is between turns: both are kept
    def claude():
        explore.add(m, "t", "question:Who signed for it?", frm=DANA, graph=False)
    script = Script([[call("search", 1, query="Okafor")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="names her", bears_on_map=True)],
                     [call("done", 3, summary="-")]], during={2: claude, 3: claude})
    room, w = run(m, monkeypatch, script)
    rooms = explore.load(m, "t")[1]
    kinds = [rooms[x["to"]]["kind"] for x in rooms[room]["exits"]]
    assert "question" in kinds and w["found"] == 1


def test_a_stopped_worker_keeps_what_it_found(m, monkeypatch):
    def stop():
        raise worker.Stopped
    script = Script([[call("search", 1, query="Okafor")],
                     lambda msgs: [call("found", 2, id=first_id(msgs), how="names her", bears_on_map=True)]],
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
    import base64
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
                   tokens={"input": 1_000_000, "output": 100_000, "cache_read": 0, "cache_write": 0})
    log.append(source="gateway", kind="model-request", path="/v1/messages", status=200)
    log.append(source="worker", kind="tool-call")                     # not a model request
    s = usage.summary(m)
    agents, oc = s["rows"]
    assert agents["label"] == "Agents on explore maps" and agents["requests"] == 2
    assert agents["tokens"]["input"] == 2_000_000 and agents["cost_usd"] == 0.3     # 2 × (0.10 + 0.05)
    assert oc["label"] == "OpenCode sessions" and oc["tokens"] is None and oc["cost_usd"] is None
    assert s["cost_usd"] == 0.3 and s["unpriced"] == 1
    page = usage.pane_html(m)
    assert "2,000,000" in page and "$0.30" in page and "not recorded" in page and "Claude Code" in page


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
    assert "looked before" in script.requests[0]["messages"][0]["content"]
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
    intro = first["messages"][0]["content"]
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
    intro = script.requests[0]["messages"][0]["content"]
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
    import base64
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
