"""A document read by an agent for the lawyer reading it (docread.py, #135): its
outline, and a search in plain English. The model is scripted here; the
blocks, the placing of what it names, the kept outline, the privilege screen
and the audit log are the real thing."""
import json
from types import SimpleNamespace as NS

import pytest

from adhocdocs import annotations, docread, privscreen
from adhocdocs.ingest import ingest_paths
from adhocdocs.matter import Matter

TEXT = """MASTER SUPPLY AGREEMENT

ARTICLE I. DEFINITIONS

"Goods" means the fasteners listed in Schedule A.
"Delivery" means tender at the Buyer's dock.

ARTICLE II. DELIVERY AND RISK OF LOSS

Seller shall deliver the Goods to Dock 4. Risk of loss passes to
Buyer only when the Goods are signed for by an authorized receiving
clerk at the dock.
\fARTICLE III. NOTICE OF CLAIMS

Buyer must give written notice of any shortage within ten
business days after delivery, or the claim is waived.
"""


@pytest.fixture
def m(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    m = Matter.create(tmp_path / "m")
    f = tmp_path / "msa.txt"
    f.write_text(TEXT)
    ingest_paths(m, [f], "x", "c")
    return Matter(m.root)


def the_doc(m):
    return next(iter(m.state.documents))


class Fake:
    """A stand-in for anthropic.Anthropic: each request answers with the next tool input."""
    def __init__(self, answers):
        self.answers, self.requests = list(answers), []
        self.messages = self

    def __call__(self, **kw):
        return self


class Ctx:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return NS(get_final_message=lambda: self.msg)

    def __exit__(self, *a):
        return False


def fake(monkeypatch, answers):
    import anthropic
    f = Fake(answers)

    def stream(**kw):
        f.requests.append(kw)
        name, inp = f.answers.pop(0)
        return Ctx(NS(content=[NS(type="tool_use", id="t1", name=name, input=inp)], stop_reason="tool_use",
                      usage=NS(input_tokens=200, output_tokens=300, cache_read_input_tokens=0, cache_creation_input_tokens=900)))
    f.stream = stream
    monkeypatch.setattr(anthropic, "Anthropic", f)
    return f


def block_of(r, words):
    i = r.text.index(words)
    return next(n for n, b in enumerate(r.blocks, 1) if b.start <= i < b.end)


def test_blocks_are_whole_lines_and_know_their_page():
    text = "a\nb\n\nc\fd " + "x" * 30 + "\ne\n"
    bl = docread.blocks(text, size=20)
    assert [text[b.start:b.end] for b in bl] == ["a\nb", "c", "d " + "x" * 30, "e"]
    assert [b.page for b in bl] == [1, 1, 2, 2]
    shown = docread.render(text, bl)
    assert shown.startswith("<page 1>\n⟨1⟩ a\nb\n⟨2⟩ c\n<page 2>\n⟨3⟩ d")


def test_words_are_found_whatever_the_line_breaks():
    text = "the claim is\nwaived unless Arbi-\ntration is sought"
    assert docread.locate(text, 0, len(text), "CLAIM IS WAIVED") == (4, 19)
    s, e = docread.locate(text, 0, len(text), "arbitration is sought")
    assert text[s:e] == "Arbi-\ntration is sought"
    assert docread.locate(text, 0, len(text), "not there") is None


def test_an_outline_points_at_the_headings_and_is_kept(m, monkeypatch, capsys):
    r = docread.Reader(m, the_doc(m))
    f = fake(monkeypatch, [("outline", {"entries": [
        {"level": 1, "title": "Article II. Delivery and Risk of Loss", "heading": "ARTICLE II. DELIVERY", "block": block_of(r, "ARTICLE II")},
        {"level": 2, "title": "When risk passes", "heading": "", "block": block_of(r, "Seller shall")},
        {"level": 1, "title": "Article III. Notice", "heading": "ARTICLE III. NOTICE OF CLAIMS", "block": block_of(r, "ARTICLE II") + 1},
        {"level": 1, "title": "made up", "heading": "x", "block": 999}]})])
    out = docread.run(m, "outline", the_doc(m))
    e = out["entries"]
    assert [x["title"] for x in e] == ["Article II. Delivery and Risk of Loss", "When risk passes", "Article III. Notice"]
    # a heading found in the text is the document's own, placed on its line; a label of the agent's isn't
    assert r.text[e[0]["start"]:e[0]["end"]] == "ARTICLE II. DELIVERY AND RISK OF LOSS" and e[0]["own"]
    assert not e[1]["own"] and r.text[e[1]["start"]:].startswith("Seller shall")
    # off by one block: found in the next
    assert r.text[e[2]["start"]:e[2]["end"]] == "ARTICLE III. NOTICE OF CLAIMS"
    # kept, by the text: opened again, no request
    kept = docread.kept_outline(m, r.layer.text)
    assert kept["entries"] == e and kept["layer"] == r.layer.id
    assert docread.run(m, "outline", the_doc(m))["entries"] == e and len(f.requests) == 1
    last = [json.loads(x) for x in capsys.readouterr().out.splitlines()][-1]
    assert last["type"] == "done" and last["kept"] is True
    # recorded in the audit log, as the map's agents are
    from adhocdocs.audit import AuditLog, audit_dir
    reqs = [x for x in AuditLog(audit_dir(m)).read() if x.get("kind") == "model-request"]
    assert reqs[-1]["task"] == "outline" and reqs[-1]["doc"] == the_doc(m)


def test_a_question_is_answered_with_passages_placed_in_the_text(m, monkeypatch):
    r = docread.Reader(m, the_doc(m))
    f = fake(monkeypatch, [("find", {"note": "", "results": [
        {"block": block_of(r, "Buyer must"), "from": "Buyer must give written notice", "to": "the claim is waived.",
         "why": "Shortage claims need written notice within ten business days"},
        {"block": block_of(r, "Seller shall"), "from": "words the model made up", "to": "",
         "why": "Risk passes at signing"}]})])
    out = docread.run(m, "find", the_doc(m), query="  how long to\n report a shortage? ")
    a, b = out["results"]
    assert r.text[a["start"]:a["end"]].startswith("Buyer must give") and r.text[a["start"]:a["end"]].endswith("waived.")
    assert a["placed"]
    # first words not found: the block it names, whole
    assert not b["placed"] and r.text[b["start"]:b["end"]].startswith("Seller shall") and b["end"] > b["start"]
    assert out["query"] == "how long to report a shortage?"
    req = f.requests[0]
    assert "how long to report a shortage?" in req["messages"][0]["content"][1]["text"]


def test_every_task_sends_the_same_prefix_so_the_document_is_cached_once(m, monkeypatch):
    f = fake(monkeypatch, [("find", {"note": "nothing", "results": []}), ("outline", {"entries": []})])
    docread.run(m, "find", the_doc(m), query="anything")
    docread.run(m, "outline", the_doc(m))
    a, b = f.requests
    for k in ("model", "system", "tools", "output_config"):
        assert a[k] == b[k], k
    assert a["messages"][0]["content"][0] == b["messages"][0]["content"][0]
    assert a["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_a_document_the_screen_holds_isnt_sent(m, monkeypatch, capsys):
    f = fake(monkeypatch, [])
    annotations.write(m, "user:u", {"op": "define-tag", "tag": privscreen.PRIVILEGED})
    annotations.write(m, "user:u", {"op": "tag", "tag": privscreen.PRIVILEGED, "target": {"doc": the_doc(m)}})
    out = docread.run(Matter(m.root), "outline", the_doc(m))
    assert out["state"] == "failed" and "privilege" in out["error"] and not f.requests
    last = [json.loads(x) for x in capsys.readouterr().out.splitlines()][-1]
    assert last["state"] == "failed" and "privilege" in last["summary"]
