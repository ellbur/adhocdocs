"""The report gallery (docs/GALLERY.md): recipes, and the pages and lists they build."""

import base64
import json
import re
from pathlib import Path

import pytest

from adhocdocs import cli, gallery, lists, literate, pages, view
from adhocdocs.ingest import ingest_paths
from adhocdocs.matter import Matter

CORPUS = Path(__file__).parent.parent / "corpus"
MEMO = "memo-collection-bellwether-2026-03-16.pdf"
EMAIL = "2026-03-09_RE_INV-2026-0347_past-due.eml"
NEVER = {"in": EMAIL, "from": "the shipment was never received"}
MEMO_SAYS = {"in": MEMO, "words": "the shipment was never received"}

# a plan for each recipe with code, as its instructions describe it
PLANS = {
    "chronology": {"title": "T", "entries": [
        {"date": "2026-02", "what": "Later | in the plan.", "passage": MEMO_SAYS},
        {"what": "Dated by its email.", "group": "G", "passage": NEVER}]},
    "two-sides": {"title": "T", "sides": ["A", "B"], "issues": [
        {"issue": "Received?", "says": [[MEMO_SAYS], [NEVER, MEMO_SAYS]]},
        {"issue": "Signed?", "says": [[], [NEVER]], "searched": "zebra"}]},
    "proof-chart": {"title": "T", "elements": [
        {"element": "E1", "support": [{"passage": NEVER, "why": "w"}]},
        {"element": "E2", "support": [{"passage": NEVER}], "against": [{"passage": MEMO_SAYS}]},
        {"element": "E3", "against": [{"passage": NEVER}]},
        {"element": "E4", "searched": "zebra"}]},
    "who-knew": {"title": "T", "people": ["Zoë", "Ray"], "facts": [
        {"fact": "F", "known": {"Zoë": {"passage": NEVER, "how": "wrote it"}}}]},
    "cast": {"title": "T", "groups": [{"group": "G", "people": [
        {"name": "Zoë", "role": "Purchasing", "passage": NEVER}, {"name": "Ray", "role": "?"}]}]},
    "themes": {"title": "T", "themes": [
        {"title": 'The "pallet"', "about": "What it is.", "query": '"never received"'},
        {"title": "Picked", "about": "One.", "docs": [NEVER]}]},
    "key-documents": {"title": "T", "documents": [
        {"title": "D", "why": "W", "passage": MEMO_SAYS}, {"title": "E", "why": "W", "as": "text", "passage": NEVER}]},
    "traffic": {"title": "T"},
}
PLANS = dict(list(PLANS.items())[:3] + [("worksheet", {"title": "T", "rows": [], "calcs": []})] + list(PLANS.items())[3:])


@pytest.fixture
def m(tmp_path):
    m = Matter.create(tmp_path / "m")
    ingest_paths(m, [CORPUS / "voss-r" / MEMO, CORPUS / "muller-z" / EMAIL], "x", "c")
    m.workspace.mkdir(exist_ok=True)
    return Matter(m.root)


def build(m, name, plan=None, **kw):
    return gallery.build(m, name, plan or PLANS[name], m.workspace / "pages" / f"{name}.md", **kw)


def shown(m, name):
    return pages.render(pages.Page(m, m.workspace / "pages" / f"{name}.md"))[0]


def pane(files):
    return base64.b64decode(files["index.html"]).decode()


def test_the_shipped_recipes_are_whole(m):
    found, bad = gallery.recipes(m)
    assert not bad and [n for n, r in found.items() if r["code"]] == list(PLANS)
    for r in found.values():
        icon = (r["dir"] / "icon.svg").read_text(encoding="utf-8")
        assert set(re.findall(r"<(\w+)", icon)) <= {"svg", "rect", "line", "circle", "path"}     # what the viewer keeps
        for block in re.findall(r"```json\n(.*?)```", r["text"], re.S):
            json.loads(block)


@pytest.mark.parametrize("name", PLANS)
def test_each_recipe_builds_from_references(m, name):
    r = build(m, name)
    assert r["show"]
    for f in r.get("lists", []):
        assert lists.read(f)[1]
    if name == "traffic":
        assert "page" not in r and len(lists.read(r["lists"][0])[1]) == 1
        return
    assert r["problems"] == []
    source = Path(r["page"]).read_text(encoding="utf-8")
    prose, refs, _, _ = literate.split(source)
    assert refs and "never received" not in prose          # the words are only in the references' fingerprints
    assert not list(Path(r["page"]).parent.glob(".*"))


def test_what_the_reports_say(m):
    build(m, "chronology"), build(m, "proof-chart"), build(m, "who-knew"), build(m, "two-sides"), build(m, "themes")
    page = shown(m, "chronology")
    assert page.index("February 2026.") < page.index("March 9, 2026.")          # in order; the second dated by its email
    items = lists.read(m.workspace / "lists" / "chronology.list.jsonl")[1]
    assert [it["fields"]["date"] for it in items] == ["2026-02", "2026-03-09"] and items[1]["group"] == "G"
    page = shown(m, "proof-chart")
    assert "1 supported · 1 contested · 1 only against · 1 gap" in page and "nothing found" in page
    page = shown(m, "who-knew")
    assert re.search(r'<a href="loc:doc:[^"]*char=[^"]*">2026-03-09</a> wrote it', page) and "—" in page
    page = shown(m, "two-sides")
    assert "No statement cited." in page and page.count("<tr>") == 1 + 2 + 1    # a statement to a row
    page = shown(m, "themes")
    assert "The &#x27;pallet&#x27;" in page and "0 of the matter’s 2 documents" in page


def test_a_passage_that_isnt_clear_stops_the_build(m):
    plan = json.loads(json.dumps(PLANS["cast"]))
    plan["groups"][0]["people"][0]["passage"] = {"in": EMAIL, "from": "the zebra ate every last purchase order"}
    with pytest.raises(gallery.Unclear) as e:
        build(m, "cast", plan)
    assert e.value.problems[0]["passage"]["from"].startswith("the zebra")
    assert not (m.workspace / "pages").exists()
    with pytest.raises(gallery.GalleryError, match="the plan needs 'title'"):
        build(m, "cast", {"groups": []})


def test_nothing_is_written_over(m):
    r = build(m, "cast")
    before = Path(r["page"]).read_text(encoding="utf-8")
    with pytest.raises(gallery.GalleryError, match="exists"):
        build(m, "cast", {**PLANS["cast"], "title": "New"})
    assert Path(r["page"]).read_text(encoding="utf-8") == before
    build(m, "cast", {**PLANS["cast"], "title": "New"}, replace=True)
    assert "title: New" in Path(r["page"]).read_text(encoding="utf-8")


def test_a_customized_recipe(m):
    d = Path(gallery.copy(m, "cast", "witnesses")["dir"])
    (d / "RECIPE.md").write_text("---\ntitle: Witnesses\nblurb: <b>Who</b>\n---\nHow.\n", encoding="utf-8")
    code = (d / "build.py").read_text(encoding="utf-8")
    (d / "build.py").write_text(code.replace('"Who"', '"Witness"'), encoding="utf-8")
    build(m, "witnesses", PLANS["cast"])
    assert "<th>Witness</th>" in shown(m, "witnesses")
    page = pane(gallery.pane_html(m))
    assert "&lt;b&gt;Who&lt;/b&gt;" in page and "made for this matter" in page
    with pytest.raises(gallery.GalleryError, match="exists"):
        gallery.copy(m, "cast", "witnesses")
    with pytest.raises(gallery.GalleryError, match="bad name"):
        gallery.copy(m, "cast", "../out")


def test_showing_the_gallery_runs_nothing_and_follows_no_links(m, tmp_path):
    """The host shows it too (from the overview), and the matter's recipes are the agent's to write."""
    own = m.workspace / "gallery"
    secret = tmp_path / "secret"
    secret.write_text("SECRET", encoding="utf-8")
    d = Path(gallery.copy(m, "cast", "linked")["dir"])
    (d / "icon.svg").unlink()
    (d / "icon.svg").symlink_to(secret)
    (d / "build.py").write_text("raise SystemExit('ran')", encoding="utf-8")
    (own / "bad").mkdir()
    (own / "bad" / "RECIPE.md").symlink_to(secret)
    away = tmp_path / "away"
    away.mkdir()
    (away / "RECIPE.md").write_text("---\ntitle: SECRET\nblurb: b\n---\n", encoding="utf-8")
    (own / "dir").symlink_to(away)
    r = view.pane_for(m, "gallery", "all")
    page = pane(r["files"])
    assert r["kind"] == "gallery" and 'data-recipe="linked"' in page and "SECRET" not in page
    assert {b["name"] for b in gallery.recipes(m)[1]} == {"bad", "dir"}


def test_view_gallery(m, monkeypatch, capsys):
    sent = []
    monkeypatch.setattr(view, "command", lambda _m, c: sent.append(c) or {"pane": "p2"})
    run = lambda *args: cli.view(["--matter", str(m.root), "gallery", *args])
    run("who-knew", "two-sides", "--about", 'the "Q-3" pallet', "--why", "who-knew", "Kettering was told late")
    page = pane(sent[0]["files"])
    assert sent[0]["kind"] == "gallery"
    order = re.findall(r'data-recipe="([^"]+)"', page)
    assert order[:3] == ["who-knew", "two-sides", "chronology"] and len(order) == len(set(order)) == len(gallery.recipes(m)[0])
    # a card is only selected: it carries what "this one" is, and no prompt to copy or send
    assert page.count('data-about="the &quot;Q-3&quot; pallet"') == len(order) and "data-ask" not in page
    assert "about the &quot;Q-3&quot; pallet" in page and "Kettering was told late" in page
    with pytest.raises(SystemExit):
        run("nonesuch")
    assert "there are chronology" in capsys.readouterr().err


def test_the_command(m, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(m.workspace)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps(PLANS["key-documents"]), encoding="utf-8")
    cli.gallery(["--matter", str(m.root), "build", "key-documents", str(plan), "-o", "pages/k.md"])
    r = json.loads(capsys.readouterr().out)
    assert r["page"] == "pages/k.md" and r["show"] == ["page view pages/k.md", "view list lists/k.list.jsonl"]
    cli.gallery(["--matter", str(m.root), "show", "cast", "--code"])
    assert "def build(g, plan)" in capsys.readouterr().out
    pages.export(pages.Page(m, "pages/k.md"), "docx", tmp_path / "k.docx")       # an ordinary page
    assert (tmp_path / "k.docx.provenance.json").exists()
