"""The web corpus (tools/corpus/build_web.py): corpus/'s story with no PDFs,
for the browser demo. It must hold no PDF anywhere, and still tell the
story: the same phrases found in the same documents (now Word files, a web
page and a text transcript), with the transcript's page:line citations."""

import subprocess
import sys
from pathlib import Path

import pytest

from adhocdocs import locators
from adhocdocs.index import open_index
from adhocdocs.ingest import ingest_paths
from adhocdocs.matter import Matter
from adhocdocs.search import Options, Searcher

TOOLS = Path(__file__).parent.parent / "tools" / "corpus"


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    root = tmp_path_factory.mktemp("web") / "corpus"
    subprocess.run([sys.executable, str(TOOLS / "build_web.py"), str(root)], check=True, capture_output=True)
    return root


@pytest.fixture(scope="module")
def matter(web, tmp_path_factory):
    m = Matter.create(tmp_path_factory.mktemp("web-matter") / "matter")
    for d in sorted(web.iterdir()):
        if d.is_dir():
            ingest_paths(m, [d], d.name, f"{d.name}-2026")
    return Matter(m.root)


def search(m, q, **kw):
    s = Searcher(Matter(m.root), Options(**kw))
    return s.finish(*s.keyword(q))


def files(m, items):
    rows = open_index(m, "fields").rows()
    return sorted(f"{rows[i['loc'][4:]]['custodian']}/{rows[i['loc'][4:]]['path']}" for i in items)


def test_no_pdfs_and_a_manifest(web):
    sys.path.insert(0, str(TOOLS))
    try:
        from build_web import CUSTODIANS, pdfs
    finally:
        sys.path.remove(str(TOOLS))
    assert pdfs(web) == []
    assert sorted(p.name for p in web.iterdir() if p.is_dir()) == CUSTODIANS
    assert (web / "manifest.toml").read_text().count("[[collection]]") == len(CUSTODIANS)


def test_the_story_is_still_there(matter):
    header, items = search(matter, '"the shipment was never received"')
    assert header["exhaustive"]
    got = files(matter, items)
    for f in ["voss-r/memo-collection-bellwether-2026-03-16.docx",
              "voss-r/memo-collection-bellwether-2026-03-18-rev.docx",
              "delacroix-m/deposition-kettering-2026-04-28.txt",
              "voss-r/demand-letter-2026-03-25.docx",
              "okafor-d/2026-03-12_proof-of-delivery.eml"]:
        assert f in got
    assert len(got) == 13              # as in corpus/: the demand letter is attached to two emails
    for q, f in [('"signed for with the initials"', "voss-r/memo-collection-bellwether-2026-03-16.docx"),
                 ('"RS-2026-0412"', "voss-r/tcfl-claim-letter-2026-04-10.docx"),
                 ('"I wrote TK"', "kettering-t/receiving-discrepancy-report-RDR-0224-02.docx"),
                 ('"HH-4471"', "okafor-d/pod-TCF-889104.html")]:
        assert f in files(matter, search(matter, q)[1]), q


def test_the_text_transcript_cites_page_and_line(matter):
    _, items = search(matter, '"the shipment was never received"', where="name:deposition-kettering", by="hit")
    assert [h["pl"] for h in items] == ["6:12-6:13", "7:17"]       # as the PDF's (test_corpus)
    dep = next(d for d, r in open_index(matter, "fields").rows().items()
               if r["name"] == "deposition-kettering-2026-04-28.txt")
    r = locators.resolve(matter, f"tr:{dep}#pl=6:12,6:13")
    assert r["status"] == "exact" and r["text"].startswith("the pallet in Q-3") and r["text"].endswith("against that PO.")
