"""What the user means by "this" (#114): `view this`.

The viewer reports the narrowest thing selected in the focused pane (a
passage, a quotation, a list's rows, a map's room or cell) and then what
is around it, layer by layer outward: the paragraph, the page or document,
the list it came from, the window. Like a zipper on the whole window,
opened at the selection: Claude reads the near layers first and asks for
more (``--out``) only when it needs them.

"This" is absolute, so Claude can act on it without searching: here the
host adds what only it can work out from the files. Text selected in a
page is found in the page's source (by the text with a little before and
after it, as the viewer drew it) and given as ``at``: the file, its line
and column, and an ``old_string`` that occurs exactly once in the file, for
an edit tool to use as it is. A quotation gives its reference ID and the
directive that places it; a list's rows their lines in the list file.
"""

import json
import re
from pathlib import Path

from .matter import Matter

# Markup that the viewer doesn't draw as text: dropped on both sides before comparing.
_MARKUP = set("*_`#>[]\\")
_LINK_DEST = re.compile(r"\]\([^)\n]*\)")
_DIRECTIVE = re.compile(r":{1,2}[a-z][\w-]*\{[^}\n]*\}")
CONTEXT = 80          # the text before and after a selection the viewer sends


def _visible(s: str, skip_dest: bool = True) -> tuple[str, list[int]]:
    """``s`` as text drawn from it would compare: markup and link targets dropped, runs of
    space one space, lower case. With the index in ``s`` of each character kept."""
    drop = set()
    if skip_dest:
        for rx in (_LINK_DEST, _DIRECTIVE):
            for m in rx.finditer(s):
                drop.update(range(m.start() + (1 if rx is _LINK_DEST else 0), m.end()))
    out, idx, space = [], [], False
    for i, ch in enumerate(s):
        if i in drop or ch in _MARKUP:
            continue
        if ch.isspace():
            if not space and out:
                out.append(" ")
                idx.append(i)
            space = True
            continue
        space = False
        out.append(ch.lower())
        idx.append(i)
    return "".join(out), idx


def _norm(s: str) -> str:
    return _visible(s, skip_dest=False)[0].strip()


def quote_at(source: str, text: str, before: str = "", after: str = "") -> tuple[int, int] | None:
    """Where ``text`` (as the viewer drew it) is in ``source``: (start, end) offsets, or None.
    When it occurs more than once, the text before and after it decides; a tie is None."""
    vis, idx = _visible(source)
    want = _norm(text)
    if not want:
        return None
    hits = [i for i in range(len(vis)) if vis.startswith(want, i)]
    if not hits:
        return None
    if len(hits) > 1:
        b, a = _norm(before)[-CONTEXT:], _norm(after)[:CONTEXT]

        def score(i):
            pre, post = vis[:i].rstrip(), vis[i + len(want):].lstrip()
            n = 0
            while n < min(len(b), len(pre)) and b[-1 - n] == pre[-1 - n]:
                n += 1
            k = 0
            while k < min(len(a), len(post)) and a[k] == post[k]:
                k += 1
            return n + k
        ranked = sorted(hits, key=score, reverse=True)
        if score(ranked[0]) == score(ranked[1]):
            return None
        hits = ranked[:1]
    i = hits[0]
    return idx[i], idx[i + len(want) - 1] + 1


def anchor(source: str, start: int, end: int) -> dict:
    """An edit anchor for source[start:end]: its line and column (from 1), and ``old_string``,
    the text itself if it occurs once in the source, else it widened a line at a time until
    it does (``exact`` says which)."""
    line = source.count("\n", 0, start) + 1
    col = start - (source.rfind("\n", 0, start) + 1) + 1
    end_line = source.count("\n", 0, end) + 1
    end_col = end - (source.rfind("\n", 0, end) + 1) + 1
    a, b = start, end
    while source.count(source[a:b]) > 1 and (a > 0 or b < len(source)):
        a = source.rfind("\n", 0, max(a - 1, 0)) + 1 if a > 0 else 0
        nb = source.find("\n", b + 1)
        b = len(source) if nb < 0 else nb
    return {"line": line, "col": col, "end_line": end_line, "end_col": end_col,
            "text": source[start:end], "old_string": source[a:b], "exact": (a, b) == (start, end)}


def _file(m: Matter, source: str | None) -> Path | None:
    if not source:
        return None
    p = (m.root / source).resolve()
    root = m.root.resolve()
    return p if (p == root or root in p.parents) and p.is_file() else None


def _page_at(m: Matter, layer: dict, source: str) -> dict | None:
    """``at`` for text or a quotation selected in a page."""
    f = _file(m, source)
    if not f:
        return None
    text = f.read_text(encoding="utf-8")
    rel = str(f.relative_to(m.root.resolve()))
    if layer.get("what") == "quotation" and layer.get("ref"):
        rid = re.escape(layer["ref"])
        # the directive that places it in the prose, then its line in the ```refs block
        for rx in (rf":{{1,2}}[a-z][\w-]*\{{#{rid}(?:\}}|\s[^}}\n]*\}})", rf'^\s*\{{.*"id":\s*"{rid}".*$'):
            hit = re.search(rx, text, re.M)
            if hit:
                at = anchor(text, hit.start(), hit.end())
                return {"file": rel, "ref": layer["ref"], **at,
                        "note": "the directive that quotes it" if rx.startswith(":") else "its line in the refs block"}
        return {"file": rel, "ref": layer["ref"]}
    span = quote_at(text, layer.get("text") or "", layer.get("before") or "", layer.get("after") or "")
    if not span:
        return {"file": rel, "found": False,
                "note": "the selected text isn't in the source as drawn (from a quotation, or markup the viewer "
                        "draws differently); read the file around the heading"}
    return {"file": rel, **anchor(text, *span)}


def _list_at(m: Matter, locs: list[str], source: str) -> dict | None:
    f = _file(m, source)
    if not f:
        return None
    lines = f.read_text(encoding="utf-8").splitlines()
    found = {}
    for n, l in enumerate(lines[1:], start=2):
        try:
            loc = json.loads(l).get("loc")
        except (ValueError, AttributeError):
            continue
        if loc in locs and loc not in found:
            found[loc] = n
    return {"file": str(f.relative_to(m.root.resolve())), "lines": [found.get(x) for x in locs]}


def resolve(m: Matter, got: dict, out: int = 2) -> dict:
    """The viewer's "this" with ``at`` added where the host can, and only ``out`` layers around it."""
    layers = [x for x in [got.get("this"), *(got.get("around") or [])] if x]
    source = next((x.get("source") for x in layers if x.get("source")), None)
    for x in layers:
        if x.get("what") in ("text", "quotation") and source and source.endswith(".md"):
            at = _page_at(m, x, source)
            if at:
                x["at"] = at
            break
        if x.get("what") in ("rows", "row") and source and source.endswith(".jsonl"):
            locs = [r.get("loc") for r in x.get("rows") or [x]] if x.get("rows") or x.get("loc") else []
            at = _list_at(m, [l for l in locs if l], source)
            if at:
                x["at"] = at
            break
    this, around = (layers[0], layers[1:]) if layers else (None, [])
    res = {"pane": got.get("pane"), "this": this, "around": around[:max(out, 0)]}
    if len(around) > out:
        res["more"] = f"{len(around) - out} more layer{'s' * (len(around) - out != 1)} out: view this --out {len(around)}"
    return res
