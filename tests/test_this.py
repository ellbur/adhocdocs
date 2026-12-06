"""`view this` (#114): text the viewer drew, found in the file it was drawn from, exactly."""
import json

from adhocdocs import this
from adhocdocs.matter import Matter

PAGE = """---
title: Memo
---
# The **delivery** dispute

Harrowgate says it [delivered](https://x.example/a) the pallet on March 3.
Bellwether says the pallet never came. The pallet was *never* signed for ::q{#pod}.

The pallet was never signed for, again.

```refs
{"id": "pod", "doc": "sha256:00"}
```
"""


def test_drawn_text_is_found_through_markup():
    for drawn, source in [("delivered the pallet on March 3", "delivered](https://x.example/a) the pallet on March 3"),
                          ("The delivery dispute", "The **delivery** dispute"),
                          ("The pallet was never signed for", None)]:
        span = this.quote_at(PAGE, drawn)
        if source is None:
            assert span is None                                  # twice: which one is for the context to say
        else:
            assert PAGE[span[0]:span[1]] == source
    assert this.quote_at(PAGE, "nowhere in it") is None


def test_the_context_decides_between_repeats():
    a = this.quote_at(PAGE, "The pallet was never signed for", before="says the pallet never came. ")
    b = this.quote_at(PAGE, "The pallet was never signed for", after=", again")
    assert PAGE[a[0]:a[1]] == "The pallet was *never* signed for"
    assert PAGE[b[0]:b[1]] == "The pallet was never signed for" and b[0] > a[0]


def test_an_anchor_is_unique_in_the_file():
    i = PAGE.index("pallet on March 3")
    at = this.anchor(PAGE, i, i + len("pallet"))                # "pallet" alone is everywhere
    assert at["line"] == 6 and at["text"] == "pallet" and not at["exact"]
    assert PAGE.count(at["old_string"]) == 1 and "pallet on March 3" in at["old_string"]
    s = PAGE.index("March 3")
    assert this.anchor(PAGE, s, s + 7) == {"line": 6, "col": PAGE[:s].split("\n")[-1].__len__() + 1, "end_line": 6,
                                          "end_col": PAGE[:s].split("\n")[-1].__len__() + 8, "text": "March 3",
                                          "old_string": "March 3", "exact": True}


def test_resolve_adds_where_this_is(tmp_path):
    m = Matter.create(tmp_path / "m")
    (m.root / "workspace" / "memo.md").write_text(PAGE, encoding="utf-8")
    page = {"what": "page", "pane": "p2", "source": "workspace/memo.md"}
    got = this.resolve(m, {"pane": "p2", "this": {"what": "text", "text": "the pallet never came"},
                           "around": [{"what": "block", "text": "…"}, page, {"what": "window"}]})
    at = got["this"]["at"]
    assert at["file"] == "workspace/memo.md" and at["line"] == 7 and at["old_string"] == "the pallet never came"
    assert [x["what"] for x in got["around"]] == ["block", "page"] and "--out 3" in got["more"]
    # a quotation: the directive that places it
    q = this.resolve(m, {"this": {"what": "quotation", "ref": "pod", "source": "workspace/memo.md"}, "around": []})
    assert q["this"]["at"]["old_string"] == "::q{#pod}" and q["this"]["at"]["line"] == 7
    # a list's rows: their lines in the file
    lp = m.root / "workspace" / "k.list.jsonl"
    lp.write_text("\n".join(json.dumps(x) for x in [{"title": "K"}, {"loc": "doc:a"}, {"loc": "doc:b"}]) + "\n")
    r = this.resolve(m, {"this": {"what": "rows", "rows": [{"loc": "doc:b"}, {"loc": "doc:z"}]},
                         "around": [{"what": "list", "source": "workspace/k.list.jsonl"}]})
    assert r["this"]["at"] == {"file": "workspace/k.list.jsonl", "lines": [3, None]}
    # nothing outside the matter is read
    out = this.resolve(m, {"this": {"what": "text", "text": "root", "source": "../../etc/passwd"}, "around": []})
    assert "at" not in out["this"]
