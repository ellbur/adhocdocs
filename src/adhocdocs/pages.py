"""Literate pages: render, check and export (see literate.py for the format).

A page is a Markdown file with optional YAML front matter (``title``,
``cite-style``, ``cite-exhibits``, ``wide: true`` for a page of tables), directives for quotations, and a ``refs`` block at the
end. The renderer fills in every quotation from the document; the source
has no way to supply quotation text.

Citations come from the reference's locator, the document's cite-as name
and the page's ``cite-style``. Cite-as names live in
``workspace/cite-as.jsonl`` (``{"doc": ..., "cite": "Müller Email"}``),
outside the document's identity; without one, a name is made from the
metadata. A cite style is ``default``, ``filename`` (the default, naming each
document by its file name), or the path of a Python file defining
``cite(info: dict) -> str``. A page of a PDF that has printed page numbers
elsewhere but none on that page is cited by its place in the file ("at PDF
p. 37"), never as if that were its printed number.
"""

import html
import importlib.util
import json
import re
from datetime import datetime
from pathlib import Path

import yaml
from markdown_it import MarkdownIt
from mdit_py_plugins.footnote import footnote_plugin

from . import literate, locators
from .literate import Resolved
from .matter import Matter
from .objects import sha256

MONTHS = ["Jan.", "Feb.", "Mar.", "Apr.", "May", "June", "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec."]
FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)


class PageError(Exception):
    pass


class Page:
    def __init__(self, m: Matter, path):
        self.m = m
        self.path = Path(path)
        self.source = self.path.read_text(encoding="utf-8")
        fm = FRONT.match(self.source)
        self.meta = (yaml.safe_load(fm.group(1)) or {}) if fm else {}
        body = self.source[fm.end():] if fm else self.source
        self.prose, refs, self.ref_problems, _ = literate.split(body)
        self.refs = {r["id"]: r for r in refs}
        self._resolved = {}
        self._cite_as = None
        self._meta = {}
        self._styles = {}
        self._shown = {}
        self.sheets = None      # for a PDF: a worksheet's marked pages, put at the end
        self.worksheets = {}    # what each shows, while rendering
        self.images = {}        # name -> PNG, for pictures of pages in the last render

    def resolved(self, rid) -> Resolved:
        if rid not in self._resolved:
            ref = self.refs.get(rid)
            self._resolved[rid] = literate.resolve(self.m, ref) if ref else Resolved(rid, "broken", error="no such reference")
        return self._resolved[rid]

    def styles(self, r: Resolved) -> tuple[list, str | None]:
        if r.layer.id not in self._styles:
            from .quoting import styles_for
            self._styles[r.layer.id] = styles_for(self.m, r.doc, r.layer)
        return self._styles[r.layer.id]

    def shown(self, d, r: Resolved) -> dict:
        """How a quotation directive shows its reference: ``as``, an error,
        and for pictures their crops, for formatted text its runs and source."""
        key = (d.id, tuple(sorted(d.opts.items())))
        if key not in self._shown:
            want, err = literate.shown_as(self.m, d, r)
            out = {"as": want, "error": err}
            if not err and want == "image":
                from .quoting import crops
                out["crops"] = crops(self.m, r, highlight=d.opts.get("highlight") in ("yes", "true", "1"))
            if not err and want == "rich":
                out["styles"], out["source"] = self.styles(r)
            self._shown[key] = out
        return self._shown[key]

    def check(self) -> list[dict]:
        return literate.check(self.m, self.source[FRONT.match(self.source).end():] if FRONT.match(self.source) else self.source)

    # -- citations -----------------------------------------------------------------------

    def cite_as(self, doc: str) -> str | None:
        if self._cite_as is None:
            self._cite_as = {}
            f = self.m.workspace / "cite-as.jsonl"
            if f.exists():
                for line in f.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        row = json.loads(line)
                        self._cite_as[locators.parse("doc:" + row["doc"].removeprefix("doc:"), self.m.objects)["doc"]] = row["cite"]
        return self._cite_as.get(doc)

    def doc_meta(self, doc: str) -> dict:
        if doc not in self._meta:
            h = self.m.state.metadata.get(doc)
            self._meta[doc] = self.m.objects.get_object(h) if h else {}
        return self._meta[doc]

    def cite_info(self, r: Resolved, signal=None) -> dict:
        """What a cite style gets: the document's name and kind, date, pages,
        page:line range, printed page labels, and whether emphasis was added."""
        meta = self.doc_meta(r.doc)
        info = {"doc": r.doc, "cite_as": self.cite_as(r.doc), "kind": meta.get("kind"), "name": meta.get("name"),
                "title": meta.get("title"), "date": meta.get("date"), "from": meta.get("from_names") or meta.get("from"),
                "to": meta.get("to_names") or meta.get("to"), "signal": signal,
                "emphasis_added": any("emphasis" in a for a in r.alter)}
        if r.quoted:
            segs = self.m.objects.get_jsonl(self.m.objects.get_object(r.layer.id).get("segments"))
            lines = [s["label"] for s in segs if s["kind"] == "line" and any(s["start"] < p.end and p.start < s["end"] for p in r.parts)]
            if lines:
                info["lines"] = [lines[0], lines[-1]]
            if "\f" in r.text:
                info["pages"] = [locators.page_of(r.text, r.parts[0].start), locators.page_of(r.text, r.parts[-1].end - 1)]
                labels = {}
                for s in segs:
                    if s["kind"] == "page-label":
                        labels[locators.page_of(r.text, s["start"])] = s["label"]
                if all(p in labels for p in info["pages"]):
                    info["page_labels"] = [labels[p] for p in info["pages"]]
                info["has_page_labels"] = bool(labels)
        elif r.kind == "bytes":
            info["bytes"] = list(r.select["bytes"])
        elif r.kind == "interp":
            info["interpretation"] = r.interp["title"]
        else:
            sel = (self.refs.get(r.id) or {}).get("select") or {}
            if "cells" in sel:
                info["cells"], info["sheet"] = sel["cells"], sel.get("sheet")
            if "page" in sel:
                info["pages"] = sel["page"] if isinstance(sel["page"], list) else [sel["page"], sel["page"]]
        from .produce import bates_for
        pages = list(range(info["pages"][0], info["pages"][1] + 1)) if info.get("pages") else None
        info["bates"] = bates_for(self.m, r.doc, pages)
        want = self.meta.get("cite-exhibits")
        if want:
            from .exhibits import exhibit_for
            info["exhibit"] = exhibit_for(self.m, r.doc, pages, None if want is True else str(want))
        return info

    def cite(self, r: Resolved, signal=None) -> str:
        if r.kind == "meta":
            return self.cite_meta(r, signal)
        if r.kind == "list":
            n, h = len(r.listing["docs"]), r.listing["header"]
            what = html.escape(h.get("title") or str(page.refs[r.id]["list"]))
            if r.listing["point"]:
                what += f", point “{html.escape(r.listing['point'])}”"
            return f'{html.escape(signal) + " " if signal else ""}<i>{what}</i> ({n} document{"s" * (n != 1)})'
        if r.kind == "worksheet":
            return f'{html.escape(signal) + " " if signal else ""}<i>{html.escape(r.worksheet.title)}</i> (worksheet)'
        if r.kind == "search":
            n = len(r.search["docs"])
            return (f'{html.escape(signal) + " " if signal else ""}search [{html.escape(r.search["header"]["query"])}] '
                    f'({n} document{"s" * (n != 1)})')
        if r.kind == "interp":
            return "Your agent’s reading of " + self.cite(_doc_only(r), signal) + f" ({html.escape(r.interp['title'])})"
        style = self.meta.get("cite-style", "default")
        info = self.cite_info(r, signal)
        if style == "filename":
            # the document by its file name (a cite-as name still wins)
            info["cite_as"] = info.get("cite_as") or info.get("name") or info["doc"][7:19]
            return default_cite(info)
        if style == "default":
            return default_cite(info)
        spec = importlib.util.spec_from_file_location("cite_style", (self.path.parent / style).resolve())
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return html.escape(mod.cite(info))


    def cite_meta(self, r: Resolved, signal=None) -> str:
        """A metadocument cited as a whole: what it is and how much (a cite
        style gets ``metadocument``, with each document's own info in
        ``documents``, and can cite them one by one)."""
        md = r.meta
        style = self.meta.get("cite-style", "default")
        if style not in ("default", "filename"):
            info = {"metadocument": {k: md[k] for k in ("ref", "grain", "name", "first", "last") if k in md},
                    "documents": [self.cite_info(Resolved(r.id, "exact", doc=d)) for d in md["docs"]], "signal": signal}
            spec = importlib.util.spec_from_file_location("cite_style", (self.path.parent / style).resolve())
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if hasattr(mod, "cite_meta"):
                return html.escape(mod.cite_meta(info))
            return "; ".join(html.escape(mod.cite(i)) for i in info["documents"])
        n = md["documents"]
        what = {"thread": ("thread", "message"), "family": ("family", "document"), "copies": ("item", "copy"),
                "versions": ("text", "version"), "new": ("message, without the text it quotes", "copy"),
                "bundle": ("bundle", "document")}.get(md["grain"], ("set", "document"))
        when = _range(_date(md.get("first")), _date(md.get("last"))) if md.get("first") else None
        out = (f"{html.escape(signal)} " if signal else "") + f"the {what[0]} “{html.escape(md['name'])}”"
        unit = what[1] if n == 1 else what[1][:-1] + "ies" if what[1].endswith("y") else what[1] + "s"
        out += f" ({n} {unit}"
        return out + (f", {when})" if when else ")")


def _date(d: str | None) -> str | None:
    if not d:
        return None
    try:
        t = datetime.fromisoformat(d)
    except ValueError:
        return None
    return f"{MONTHS[t.month - 1]} {t.day}, {t.year}"


def _range(a: str, b: str) -> str:
    if a == b:
        return a
    pa, _, la = a.partition(":")
    pb, _, lb = b.partition(":")
    if la and pa == pb:
        return f"{a}–{lb}"
    return f"{a}–{b}"


def default_name(info: dict) -> str:
    if info.get("cite_as"):
        return info["cite_as"]
    title = info.get("title") or ""
    m = re.match(r"Deposition of ([^-–,(]+)", title)
    if m:
        return f"{m.group(1).split()[-1]} Dep."
    if info.get("kind") == "email":
        who = info.get("from") or []
        to = info.get("to") or []
        s = "Email"
        if who:
            s += f" from {who[0]}"
        if to:
            s += f" to {to[0]}"
        return s
    if title:
        return title
    name = info.get("name") or info["doc"][7:19]
    return name.rsplit(".", 1)[0]


def bates_range(a: str, b: str) -> str:
    """HFS000124–25: the end keeps only the digits that change (at least two)."""
    if a == b:
        return a
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    return f"{a}–{b[min(i, len(b) - 2):]}"


def default_cite(info: dict) -> str:
    """Jones Dep. 14:3–15:7 · Ex. 12 at 3 (with ``cite-exhibits: true``, or
    the name of an exhibit set) · HFS000124–25 (a produced document's pages) ·
    Warehouse Log at 2 · Email from Zoë Müller to Dana Okafor (Mar. 9, 2026),
    with "(emphasis added)" when needed."""
    s = default_name(info)
    ex = info.get("exhibit")
    if ex and not info.get("lines"):
        from .exhibits import short
        s = short(ex["label"])
        if ex.get("pages"):
            a, b = ex["pages"]
            s += f" at {a}" if a == b else f" at {a}–{b}"
        if info.get("emphasis_added"):
            s += " (emphasis added)"
        return f"<i>{html.escape(info['signal'])}</i> " + html.escape(s) if info.get("signal") else html.escape(s)
    if info.get("bates") and not info.get("lines"):
        s = bates_range(*info["bates"])
        if info.get("emphasis_added"):
            s += " (emphasis added)"
        return f"<i>{html.escape(info['signal'])}</i> " + html.escape(s) if info.get("signal") else html.escape(s)
    if info.get("lines"):
        s += " " + _range(*info["lines"])
    elif info.get("page_labels"):
        a, b = info["page_labels"]
        s += f" at {a}" if a == b else f" at {a}–{b}"
    elif info.get("pages") and info.get("kind") in ("pdf", "image"):
        # a document with printed page numbers, at a page without one: its place in the file, said
        # so, not passed off as a printed number
        a, b = info["pages"]
        at = "PDF p." if a == b else "PDF pp."
        if info.get("has_page_labels"):
            s += f" at {at} {a}" if a == b else f" at {at} {a}–{b}"
        else:
            s += f" at {a}" if a == b else f" at {a}–{b}"
    elif info.get("cells"):
        s += f" ({'sheet ' + info['sheet'] + ', ' if info.get('sheet') else ''}cells {info['cells']})"
    elif info.get("bytes"):
        a, b = info["bytes"]
        s += f" at bytes {a}–{b - 1}" if b - a > 1 else f" at byte {a}"
    elif info.get("kind") == "email" and _date(info.get("date")):
        s += f" ({_date(info['date'])})"
    if info.get("emphasis_added"):
        s += " (emphasis added)"
    if info.get("signal"):
        s = f"<i>{html.escape(info['signal'])}</i> " + html.escape(s)
    else:
        s = html.escape(s)
    return s


# -- rendering -------------------------------------------------------------------------------

def _loc(r: Resolved, s=None, e=None) -> str:
    if s is None:
        return "doc:" + r.doc
    return locators.format({"doc": r.doc, "layer": r.layer.id, "select": {"char": [s, e]}})


STYLE_TAGS = (("b", "b"), ("i", "i"), ("u", "u"), ("s", "s"), ("sup", "sup"), ("sub", "sub"))


def quote_html(page: Page, r: Resolved, block: bool, layout: str, styles=()) -> str:
    """Each run of document text is a ``data-text`` span the viewer fills in
    from the store; the text inside is the renderer's own copy, for display
    outside the viewer. Marks are the renderer's, styled apart. With
    ``styles`` (as=rich), runs carry their formatting from the original."""
    out = []
    for p in literate.pieces(r, layout=layout, inline=not block, styles=styles):
        if "mark" in p:
            out.append(f'<span class="adhoc-mark">{html.escape(p["mark"])}</span>')
        else:
            t = html.escape(p["text"])
            if layout == "lines":
                t = t.replace("\n", "<br>\n")
            span = f'<span data-text="{_loc(r, p["start"], p["end"])}" data-normalize="{"lines" if layout == "lines" else ("block" if block else "inline")}">{t}</span>'
            for key, tag in STYLE_TAGS:
                if key in p.get("style", ()):
                    span = f"<{tag}>{span}</{tag}>"
            out.append(f"<em>{span}</em>" if p["em"] else span)
    classes = "adhoc-quote" + (" adhoc-rich" if styles else "") + (" adhoc-low-confidence" if r.low_confidence else "") + (" adhoc-reanchored" if r.status == "re-anchored" else "")
    body = "".join(out)
    href = _loc(r, r.parts[0].start, r.parts[-1].end)
    check = ocr_check_html(r, href) if getattr(page, "review", True) else ""
    if block:
        return (f'<blockquote class="{classes}" data-ref="{r.id}" data-status="{href}"><a href="loc:{href}">{body}</a>'
                f'{" " + check if check else ""}</blockquote>')
    return f'<q class="{classes}" data-ref="{r.id}" data-status="{href}"><a href="loc:{href}">{body}</a></q>' + \
        (" " + check if check else "")


def ocr_check_html(r: Resolved, href: str) -> str:
    """For a quotation with low-confidence OCR words: a marker that opens the
    quotation on the page image (``data-mode="page"``), to compare the text
    with what the page shows. Only in pages for review, not exports."""
    if not r.low_confidence:
        return ""
    ps = r.low_confidence_pages
    where = (f"page {ps[0]}" if len(ps) == 1 else f"pages {ps[0]}–{ps[-1]}") if ps else "the page"
    return (f'<a class="adhoc-mark adhoc-ocr-check" href="loc:{href}" data-mode="page" '
            f'title="Some of this text was read by OCR with low confidence: compare it with the page image">'
            f'[check {where}]</a>')


def _sel_loc(r: Resolved) -> str:
    return locators.format({"doc": r.doc, **({"layer": r.layer.id} if r.layer else {}), "select": r.select})


def image_html(page: Page, r: Resolved, crops, images: str) -> str:
    """Pictures of the page; ``images`` is "data" (inline, for a file that
    stands alone) or "files" (img/<hash>.png, for a bundle)."""
    import base64
    from .objects import sha256
    out = []
    for c in crops:
        if images == "data":
            src = "data:image/png;base64," + base64.b64encode(c.png).decode()
        else:
            src = f"img/{sha256(c.png)[7:23]}.png"
            page.images[src] = c.png
        href = _loc(r, r.parts[0].start, r.parts[-1].end) if r.quoted else _sel_loc(r)
        out.append(f'<a href="loc:{href}"><img src="{src}" alt="{html.escape(c.alt)}" title="page {c.page}"></a>')
    if any(c.rendered for c in crops):
        out.append(f'<figcaption class="adhoc-mark">{RENDERED_NOTE}</figcaption>')
    return f'<figure class="adhoc-quote adhoc-image" data-ref="{r.id}">{"".join(out)}</figure>'


RENDERED_NOTE = "Set from the document's text by adhocdocs, not its original layout."


def table_html(r: Resolved) -> str:
    width = max(len(row) for row in r.cells)
    rows = "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row + [""] * (width - len(row))) + "</tr>"
                   for row in r.cells)
    return (f'<figure class="adhoc-quote adhoc-cells" data-ref="{r.id}"><a href="loc:{_sel_loc(r)}">'
            f'<table>{rows}</table></a></figure>')


def cells_text(r: Resolved) -> str:
    """Cells shown inline: each row's cells joined by "; ", rows by " / "."""
    return " / ".join("; ".join(c for c in row if c) for row in r.cells)


def hex_quote_html(r: Resolved, block: bool) -> str:
    """Bytes, quoted: a hex dump in a block, hex digits inline."""
    from . import raw
    href = _sel_loc(r)
    if block:
        dump = raw.hexdump_text(r.data, r.select["bytes"][0])
        return (f'<figure class="adhoc-quote adhoc-bytes" data-ref="{r.id}" data-status="{href}"><a href="loc:{href}">'
                f'<pre class="adhoc-hex">{html.escape(dump)}</pre></a></figure>')
    return f'<code class="adhoc-quote adhoc-bytes" data-ref="{r.id}"><a href="loc:{href}">{html.escape(r.data.hex(" "))}</a></code>'


def interp_html(page: Page, d, r: Resolved, images: str) -> str:
    """An interpretation: a captioned figure in a block, or inline its value
    marked as Claude's reading, with the reading's source cited."""
    from . import interp
    want, err = literate.shown_as(page.m, d, r)
    if err:
        return broken_html(d.id, err)
    names = {r.doc: re.sub("<[^>]+>", "", page.cite(_doc_only(r)))}
    if d.kind == "interp-block":
        return interp.figure_html(page.m, r.interp, r.ptr, want, page.images, images == "data", names)
    value = interp.value_of(page.m, r.interp, r.ptr)
    text = interp.as_text(page.m, r.interp, value, want)
    cap = re.sub("<[^>]+>", "", interp.caption(page.m, r.interp, r.ptr, names))
    frag = f'<span class="adhoc-interp" data-interp="{html.escape(r.interp["name"])}" title="{html.escape(cap)}">{html.escape(text)}</span>'
    if d.opts.get("cite", "inline") != "none":
        frag += f' <span class="adhoc-mark">(your agent’s reading of {names[r.doc]})</span>'
    return frag


def _doc_only(r: Resolved) -> Resolved:
    return Resolved(r.id, r.status, doc=r.doc)


def broken_html(rid: str, error: str | None) -> str:
    return f'<span class="adhoc-broken" data-ref="{html.escape(rid)}">[broken reference: {html.escape(rid)}' + \
        (f" ({html.escape(error)})" if error else "") + "]</span>"


BLOCKS = ("block", "interp-block", "cluster", "cluster-end", "worksheet")


def worksheet_view(page: Page, r: Resolved, images: str):
    """A worksheet's pictures and citations, kept while the page is rendered."""
    from .worksheetview import Viewed
    if (r.id, images) not in page.worksheets:
        page.worksheets[r.id, images] = Viewed(page, r.id, r.worksheet, images)
    return page.worksheets[r.id, images]


def worksheet_html(page: Page, d, r: Resolved, images: str) -> str:
    from . import worksheetview
    want, err = literate.shown_as(page.m, d, r)
    if err:
        return broken_html(d.id, err)
    v = worksheet_view(page, r, images)
    if d.kind == "calc":
        return worksheetview.value_html(v, d.opts["of"])
    return worksheetview.pages_html(v) if want == "pages" else worksheetview.ledger_html(v)


def prepare(page: Page) -> tuple[str, dict]:
    """The prose with each directive replaced by a placeholder token, and
    token -> (kind, directive, resolution)."""
    prose = page.prose
    fills = {}
    ds = literate.directives(prose)
    # a cluster's closing ::: line is a placeholder too: its documents go there, after the description
    ends, _ = literate.clusters(prose)
    for d in [d for d in ds if d.kind == "cluster"]:
        a, b = ends.get(d.start, (len(prose), len(prose)))          # left open: closed at the end
        ds.append(literate.Directive("cluster-end", d.id, d.opts, a, b))
    ds.sort(key=lambda d: (d.start, d.kind == "cluster-end"))
    out, pos = [], 0
    for i, d in enumerate(ds):
        out.append(prose[pos:d.start])
        pos = d.end
        token = f"ADHOCFILL{i}X"
        r = page.resolved(d.id)
        if d.kind == "link":
            fills[token] = ("link", d, r)
            out.append(f"](ADHOCLINK{i}X)")
            continue
        fills[token] = ("node", d, r)
        out.append(f"\n\n{token}\n\n" if d.kind in BLOCKS else token)
    out.append(prose[pos:])
    return "".join(out), fills


def markdown() -> MarkdownIt:
    return MarkdownIt("commonmark", {"html": False}).use(footnote_plugin).enable("table")


def layout_of(d, r, page=None) -> str:
    """Block quotations keep line breaks for transcripts, and for formatted
    Word text, where each paragraph is a line."""
    if d.opts.get("layout"):
        return d.opts["layout"]
    if d.kind != "block" or not r.layer:
        return "flow"
    if r.layer.view == "transcript":
        return "lines"
    if d.opts.get("as") == "rich" and page and page.doc_meta(r.doc).get("kind") == "docx":
        return "lines"
    return "flow"


def render(page: Page, standalone=True, images="data", review=True) -> tuple[str, list[dict]]:
    """Static HTML for a page pane (or a browser), and the check results.
    Pictures of pages are inline (``images="data"``) or, for a bundle the
    viewer can show, files named in ``page.images`` (``"files"``).
    ``review``: with the markers for checking quotations against their
    pages (an export leaves them out)."""
    page.images, page.review, page.worksheets = {}, review, {}
    source, fills = prepare(page)
    footnotes = []
    body = markdown().render(source)

    for token, (kind, d, r) in fills.items():
        i = token[len("ADHOCFILL"):-1]
        if kind == "link":
            href = ("#broken" if r.status == "broken" else f"#adhoc-check-{r.id}" if r.kind == "search" else
                    f"#adhoc-list-{r.id}" if r.kind == "list" else
                    f"#ws-{r.id}-calc-{r.worksheet.calcs[0].name}" if r.kind == "worksheet" and r.worksheet.calcs else
                    f"loc:{_loc(r) if not r.quoted else _loc(r, r.parts[0].start, r.parts[-1].end)}")
            title = f' title="{html.escape(re.sub("<[^>]+>", "", page.cite(r)))}: opens its first document"' if r.kind == "meta" else ""
            body = body.replace(f'href="ADHOCLINK{i}X"', f'href="{html.escape(href)}"{title}')
            continue
        if d.kind in ("cluster", "cluster-end"):
            err = r.error if r.status == "broken" else literate.shown_as(page.m, d, r)[1]
            frag = cluster_html(page, d, r, err, d.kind == "cluster")
        elif r.status == "broken":
            frag = broken_html(d.id, r.error)
        elif d.kind in ("interp", "interp-block"):
            frag = interp_html(page, d, r, images)
        elif d.kind in ("worksheet", "calc"):
            frag = worksheet_html(page, d, r, images)
        elif d.kind in ("checked", "listed"):
            err = literate.shown_as(page.m, d, r)[1]
            if err:
                frag = broken_html(d.id, err)
            else:
                # a badge where the claim is, and the documents behind it just after the paragraph
                # (or list item) it is in: a <details> can't sit inside a <p>
                badge, block = (checked_html if d.kind == "checked" else listed_html)(page, r)
                at = body.find(token)
                ends = [e for e in (body.find("</p>", at), body.find("</li>", at)) if e >= 0]
                if at >= 0 and ends:
                    end = min(ends)
                    close = "</p>" if body.startswith("</p>", end) else "</li>"
                    body = body[:end + len(close)] + block + body[end + len(close):] if close == "</p>" else \
                        body[:end] + block + body[end:]
                    frag = badge
                else:
                    frag = badge + block
        else:
            cite_mode = d.opts.get("cite", "inline")
            citation = page.cite(r, d.opts.get("signal"))
            if d.kind == "cite":
                frag = f'<cite data-ref="{d.id}">{citation}</cite>'
            else:
                shown = page.shown(d, r)
                if shown["error"]:
                    frag = broken_html(d.id, shown["error"])
                elif shown["as"] == "hex":
                    frag = hex_quote_html(r, d.kind == "block")
                elif shown["as"] == "image":
                    frag = image_html(page, r, shown["crops"], images)
                elif shown["as"] == "table":
                    frag = table_html(r)
                elif r.kind == "cells":
                    frag = f'<q class="adhoc-quote" data-ref="{r.id}"><a href="loc:{_sel_loc(r)}">{html.escape(cells_text(r))}</a></q>'
                else:
                    frag = quote_html(page, r, d.kind == "block", layout_of(d, r, page),
                                      (shown.get("styles") or ()) if shown["as"] == "rich" else ())
                if not shown["error"]:
                    if cite_mode == "footnote":
                        footnotes.append(citation)
                        n = len(footnotes)
                        frag += f'<sup class="adhoc-fn"><a href="#adhoc-fn{n}" id="adhoc-fnref{n}">{n}</a></sup>'
                    elif cite_mode != "none":
                        cite_el = f'<cite data-ref="{d.id}">{citation}</cite>'
                        frag = frag + f'<p class="adhoc-cite">{cite_el}</p>' if d.kind == "block" else f"{frag} ({cite_el})"
        if d.kind in BLOCKS:
            body = body.replace(f"<p>{token}</p>", frag)
        body = body.replace(token, frag)
    # clusters one after another sit side by side
    body = re.sub(r'<section class="adhoc-cluster".*?</section>(?:\s*<section class="adhoc-cluster".*?</section>)*',
                  lambda m: f'<div class="adhoc-clusters">{m.group()}</div>', body, flags=re.S)

    if footnotes:
        body += '<section class="adhoc-footnotes"><ol>' + "".join(
            f'<li id="adhoc-fn{n}">{c} <a href="#adhoc-fnref{n}">↩</a></li>' for n, c in enumerate(footnotes, 1)) + "</ol></section>"
    title = page.meta.get("title")
    if title:
        body = f"<h1 class=\"adhoc-title\">{html.escape(str(title))}</h1>\n" + body
    results = page.check()
    if standalone:
        from .interp import STYLE
        if page.worksheets:
            from .worksheetview import STYLE as WORKSHEET_STYLE
            STYLE += WORKSHEET_STYLE
        body = STANDALONE.format(width="72em" if page.meta.get("wide") else "42em",
                                 title=html.escape(str(title or page.path.stem)), body=body, interp_style=STYLE)
    return body, results


STANDALONE = """<!doctype html>
<html><head><meta charset="utf-8"><title>{title}</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
<style>
body {{ font: 16px/1.5 Georgia, serif; max-width: {width}; margin: 2em auto; padding: 0 1em; color: #222; }}
table {{ border-collapse: collapse; width: 100%; font-size: .92em; margin: 1em 0; }}
th {{ text-align: left; border-bottom: 2px solid #bbb; padding: .35em .6em; }}
td {{ border-bottom: 1px solid #ddd; padding: .5em .6em; vertical-align: top; }}
.adhoc-quote span[data-text] {{ background: #eef4ff; }}
.adhoc-quote a {{ color: inherit; text-decoration: none; }}
blockquote.adhoc-quote {{ margin: 1em 2em; }}
.adhoc-mark {{ color: #555; }}
.adhoc-cite {{ margin: -0.5em 2em 1em; }}
.adhoc-reanchored {{ outline: 1px dashed #c90; }}
.adhoc-low-confidence {{ text-decoration: underline wavy #c90; }}
.adhoc-ocr-check {{ font-size: 0.8em; color: #a60; text-decoration: none; white-space: nowrap; }}
.adhoc-broken {{ color: #fff; background: #c00; padding: 0 .3em; }}
.adhoc-check-badge {{ font-size: .8em; color: #2a6; text-decoration: none; border: 1px solid #bdb; border-radius: 3px;
  padding: 0 .3em; white-space: nowrap; }}
.adhoc-check-badge.adhoc-check-against {{ color: #c30; border-color: #ebb; }}
details.adhoc-check {{ font-size: .85em; color: #555; margin: -.6em 0 .8em 1.5em; }}
details.adhoc-check[open] {{ padding: .4em .8em; border-left: 3px solid #ccd; }}
details.adhoc-check summary {{ cursor: pointer; }}
details.adhoc-check ol {{ margin: .4em 0; padding-left: 1.5em; }}
details.adhoc-check li {{ margin: .3em 0; }}
details.adhoc-check li.adhoc-against {{ border-left: 3px solid #c30; padding-left: .4em; }}
.adhoc-check-why {{ color: #c30; }}
.adhoc-check-not {{ color: #555; }}
.adhoc-check-proposed {{ color: #555; font-size: .95em; }}
.adhoc-check-open {{ color: #a60; font-size: .95em; font-weight: 600; }}
.adhoc-check-badge.adhoc-check-pending {{ color: #a60; border-color: #e8c98a; }}
.adhoc-read {{ color: #2a6; font-size: .85em; }}
.adhoc-unread {{ color: #a60; font-size: .85em; }}
.adhoc-list-badge {{ color: #36a; border-color: #bcd; }}
.adhoc-list-why {{ color: #333; }}
.adhoc-clusters {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(17em, 1fr)); gap: .8em; margin: 1em 0; }}
.adhoc-cluster {{ border: 1px solid #d5d9e0; border-radius: 6px; padding: .5em .9em .6em; }}
h3.adhoc-cluster-title {{ font-size: 1.05em; margin: .2em 0 .3em; }}
.adhoc-cluster-desc p {{ margin: .3em 0; }}
details.adhoc-cluster-docs {{ font-size: .85em; color: #555; margin-top: .4em; }}
details.adhoc-cluster-docs summary {{ cursor: pointer; color: #36a; }}
details.adhoc-cluster-docs ol {{ margin: .4em 0; padding-left: 1.5em; }}
details.adhoc-cluster-docs li {{ margin: .3em 0; }}
.adhoc-snippet {{ color: #333; font-size: .95em; }}
figure.adhoc-quote {{ margin: 1em 2em; }}
figure.adhoc-image img {{ max-width: 100%; border: 1px solid #ccc; display: block; margin-bottom: .3em; }}
figure.adhoc-cells {{ margin: 1em 0; }}
figure.adhoc-cells table {{ border-collapse: collapse; width: 100%; font: 11px/1.3 system-ui, sans-serif; }}
figure.adhoc-cells td {{ border: 1px solid #ccc; padding: 2px 6px; }}
{interp_style}
</style></head><body>
{body}
</body></html>
"""


# -- export ------------------------------------------------------------------------------------

def provenance(page: Page) -> list[dict]:
    rows = []
    for d in literate.directives(page.prose):
        if d.kind not in ("q", "block"):
            continue
        r = page.resolved(d.id)
        shown = page.shown(d, r)
        row = {"id": d.id, "status": r.status, "as": shown["as"]}
        if r.kind == "text":
            row.update(locators=[{"doc": r.doc, "layer": r.layer.id, "select": {"char": [p.start, p.end]},
                                  "quote": locators.make_quote(r.text, p.start, p.end)} for p in r.parts],
                       rendered=literate.plain(literate.pieces(r, inline=d.kind != "block")), alterations=r.alter)
            if shown["as"] == "rich":
                row["formatting"] = shown.get("source") or "none found in the original"
        elif r.kind == "bytes":
            row.update(locators=[{"doc": r.doc, "select": r.select, "quote": raw_fingerprint(r.data)}],
                       rendered=r.data.hex(" "))
        elif r.kind == "cells":
            text = "\n".join("\t".join(row_) for row_ in r.cells)
            row.update(locators=[{"doc": r.doc, "layer": r.layer.id, "select": r.select, "quote": {"exact": text}}], rendered=text)
        else:
            row.update(locators=[{"doc": r.doc, "select": r.select}], rendered=" ".join(c.alt for c in shown.get("crops", [])))
        if shown.get("crops"):
            row["images"] = [{"page": c.page, "rect": c.rect, "sha256": sha256(c.png), "words": c.alt,
                              "of": "the text set as pages by adhocdocs" if c.rendered else "the document's pages"}
                             for c in shown["crops"]]
        row["citation"] = re.sub("<[^>]+>", "", page.cite(r, d.opts.get("signal")))
        rows.append(row)
    return rows


def raw_fingerprint(data: bytes) -> dict:
    from .raw import fingerprint
    return fingerprint(data)


def interpretations(page: Page) -> list[dict]:
    """What an export records for each interpretation it shows: never a
    quotation, but exactly which reading, of what, made by what."""
    from . import interp
    rows = []
    for d in literate.directives(page.prose):
        if d.kind not in ("interp", "interp-block"):
            continue
        r = page.resolved(d.id)
        rec = r.interp
        want, _ = literate.shown_as(page.m, d, r)
        value = interp.value_of(page.m, rec, r.ptr)
        rows.append({"id": d.id, "interpretation": rec["name"], "title": rec["title"], "about": rec.get("about"),
                     "unofficial": True, "inputs": rec["inputs"], "decoder": rec["decoder"], "output": rec["output"],
                     "ptr": r.ptr, "as": want,
                     "rendered": interp.as_text(page.m, rec, value, want) if want != "image" else None})
    return rows


def checks(page: Page) -> list[dict]:
    """Each search a claim was checked against (:checked), as run for this
    export: the query, its coverage and as-of, every document it found, how
    many the author read, and the passages judged against the claim."""
    rows = []
    for rid in dict.fromkeys(d.id for d in literate.directives(page.prose) if d.kind == "checked"):
        r, ref = page.resolved(rid), page.refs.get(rid) or {}
        if r.kind != "search":
            continue
        h = r.search["header"]
        rows.append({"id": rid, "query": h["query"], **({"where": ref["where"]} if ref.get("where") else {}),
                     "as_of": h.get("as_of"), "exhaustive": h.get("exhaustive"), "coverage": h.get("coverage"),
                     "documents": r.search["docs"], "read": ref.get("read"), "against": ref.get("against", []),
                     **({"note": ref["note"]} if ref.get("note") else {}), "status": r.status})
    return rows


def worksheets(page: Page) -> list[dict]:
    """Each worksheet the page shows: every number's place and value, every formula and result."""
    ids = dict.fromkeys(d.id for d in literate.directives(page.prose) if d.kind in ("worksheet", "calc"))
    return [{"id": i, "file": page.refs[i]["worksheet"], **r.worksheet.record()} for i in ids if (r := page.resolved(i)).kind == "worksheet"]


def export(page: Page, fmt: str, out: Path, allow_reanchored=False) -> dict:
    """Write the page with quotations as literal text, plus a provenance
    record. Refuses while any reference is broken, and, unless allowed,
    while any is re-anchored."""
    results = page.check()
    broken = [r for r in results if r.get("status") == "broken" or r.get("lint") in ("missing-ref", "bad-ref", "duplicate-ref")]
    if broken:
        raise PageError(f"not exporting: {len(broken)} broken reference(s): " + ", ".join(r.get("id", "?") for r in broken))
    moved = [r["id"] for r in results if r.get("status") == "re-anchored"]
    if moved and not allow_reanchored:
        raise PageError(f"not exporting: re-anchored reference(s) {', '.join(moved)}; "
                        "run page refs update, or pass --allow-reanchored")
    out = Path(out)
    html_doc, _ = render(page, standalone=True, review=False)
    if fmt == "html":
        out.write_text(html_doc, encoding="utf-8", newline="\n")
    elif fmt == "pdf":
        import pymupdf
        page.sheets = []
        html_doc, _ = render(page, standalone=True, images="files", review=False)
        archive = pymupdf.Archive()
        for name, png in page.images.items():
            archive.add((png, name))
        story = pymupdf.Story(html=html_doc, archive=archive)
        writer = pymupdf.DocumentWriter(str(out))
        more = True
        while more:
            dev = writer.begin_page(pymupdf.paper_rect("letter"))
            more, _ = story.place(pymupdf.paper_rect("letter") + (72, 72, -72, -72))
            story.draw(dev)
            writer.end_page()
        writer.close()
        if page.sheets:
            d = pymupdf.open("pdf", out.read_bytes())
            for s in page.sheets:
                pg = d.new_page(width=s.width, height=s.height)
                pg.insert_image(pg.rect, stream=s.png)
            out.write_bytes(d.tobytes(garbage=3, deflate=True))
        page.sheets = None
    elif fmt == "docx":
        from .pagedocx import write_docx
        write_docx(page, out)
    else:
        raise PageError(f"unknown format {fmt}")
    prov_path = out.with_name(out.name + ".provenance.json")
    prov = {"page": str(page.path), "page_hash": sha256(page.source.encode()), "output": str(out),
            "output_hash": sha256(out.read_bytes()), "format": fmt, "quotations": provenance(page),
            "interpretations": interpretations(page), "checks": checks(page),
            **({"worksheets": ws} if (ws := worksheets(page)) else {})}
    prov_path.write_text(json.dumps(prov, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    ev = page.m.logs["workspace"].append(op="export", page=str(page.path), output=str(out), output_hash=prov["output_hash"],
                                         provenance=str(prov_path), provenance_hash=sha256(prov_path.read_bytes()))
    return {"output": str(out), "provenance": str(prov_path), "event": ev["id"], "reanchored": moved}


# -- editing references --------------------------------------------------------------------

_QUOTE_MARKS = {"'": "'’‘", "’": "'’‘", "‘": "'’‘", '"': '"“”', "“": '"“”', "”": '"“”'}


def _words_pattern(words: str) -> str:
    """Words as typed, matched exactly except that any run of whitespace
    matches any run (line breaks included) and straight and curly quote
    marks match each other."""
    tokens = words.split()
    if not tokens:
        raise PageError("--words is empty")
    def tok(t):
        return "".join(f"[{re.escape(_QUOTE_MARKS[c])}]" if c in _QUOTE_MARKS else re.escape(c) for c in t)
    return r"\s+".join(tok(t) for t in tokens)


def _doc_name(m: Matter, doc: str) -> str:
    md = m.state.metadata.get(doc)
    return (m.objects.get_object(md).get("name") if md else None) or ""


def _docs_for(m: Matter, where: str | None) -> list[str]:
    """--in: a doc locator or hash prefix, or part of a file name (unique)."""
    if where is None:
        return m.state.live_documents()
    w = where.removeprefix("doc:")
    if re.fullmatch(r"(sha256:)?[0-9a-f]{6,64}", w):
        return [locators.parse("doc:" + w, m.objects)["doc"]]
    docs = [d for d in m.state.live_documents() if where.lower() in _doc_name(m, d).lower()]
    if not docs:
        raise PageError(f"no document's name contains {where!r}")
    return docs


def _describe(m: Matter, doc: str) -> str:
    cust = (m.objects.get_object(doc) or {}).get("custodian", "")
    return f"{doc[7:19]} {_doc_name(m, doc)}" + (f" ({cust.removeprefix('cust:')})" if cust else "")


def find_words(m: Matter, where: str | None, words: list[str], view: str | None = None) -> list[dict]:
    """Locators for quoting the given words: one text range per entry of
    ``words`` (several make an elided quotation), all in one document,
    found in its primary layer (or the layer with ``view``). Each must occur
    exactly once there, after the previous one."""
    found, repeated = {}, None
    for doc in _docs_for(m, where):
        content = m.state.documents[doc]
        if view:
            layers = [l for l in m.state.layers.get(content, []) if l.view == view]
            layer = layers[-1] if layers else None
        else:
            layer = m.state.primary_layer(content)
        if layer is None:
            continue
        text = m.objects.get_text(layer.text)
        spans, pos, ok = [], 0, True
        for w in words:
            hits = [h for h in re.finditer(_words_pattern(w), text) if h.start() >= pos]
            if len(hits) > 1 and repeated is None:
                ctx = "; ".join(f"…{text[max(0, h.start() - 30):h.end() + 30]}…".replace("\n", " ") for h in hits[:5])
                repeated = f"{w!r} occurs {len(hits)} times in {_doc_name(m, doc)}; add words to make it unique: {ctx}"
            if len(hits) != 1:
                ok = False
                break
            spans.append(hits[0].span())
            pos = hits[0].end()
        if ok:
            found[doc] = (layer, text, spans)
    if not found and repeated:
        raise PageError(repeated)
    if not found:
        hint = ""
        for doc in _docs_for(m, where)[:50]:
            layer = m.state.primary_layer(m.state.documents[doc])
            if layer and re.search(_words_pattern(words[0]), m.objects.get_text(layer.text), re.I):
                hint = f" ({words[0]!r} matches in {_doc_name(m, doc)} if case is ignored)"
                break
        scope = f"in {where}" if where else "in any one document"
        raise PageError(f"the words weren't found {scope}, exactly once and in order{hint}. "
                        "They must be the document's own words; whitespace and quote marks may differ.")
    if len(found) > 1:
        # identical copies (one email in two mailboxes) are one source: quote the first
        texts = {t for _, t, _ in found.values()}
        if len(texts) > 1:
            names = "; ".join(_describe(m, d) for d in list(found)[:10])
            raise PageError(f"the words occur in {len(found)} documents; pick one with --in: {names}")
    doc, (layer, text, spans) = next(iter(found.items()))
    return [{"doc": doc, "layer": layer.id, "select": {"char": [a, b]}, "quote": locators.make_quote(text, a, b)}
            for a, b in spans]


def find_passage(m: Matter, where: str | None, start: str, end: str | None = None, paras: int | None = None,
                 item: bool = False, pick: int | None = None, view: str | None = None, section: bool = False) -> dict:
    """A passage found from roughly its opening words (extent.py): where to
    look, in order, is what Claude read last, what it read recently, and
    then the documents ``where`` names (all of them, without it). Returns
    extent.locate's answer, with a locator when one passage is clearly it."""
    from . import extent, readlog
    cache: dict[str, extent.Layer] = {}

    def layer_of(doc, layer_id=None):
        content = m.state.documents.get(doc)
        if content is None:
            return None
        if view:
            ls = [l for l in m.state.layers.get(content, []) if l.view == view]
            layer = ls[-1] if ls else None
        elif layer_id:
            layer = next((l for l in m.state.layers.get(content, []) if l.id == layer_id), None) \
                or m.state.primary_layer(content)
        else:
            layer = m.state.primary_layer(content)
        if layer is None:
            return None
        if layer.id not in cache:
            cache[layer.id] = extent.Layer(doc, layer.id, _doc_name(m, doc), m.objects.get_text(layer.text))
        return cache[layer.id]

    rows = readlog._rows(m) if readlog.exists(m) else []
    if where == "last":
        if not rows:
            raise PageError("--in last: nothing has been read with `text` yet")
        docs = [rows[-1]["doc"]]
    else:
        docs = _docs_for(m, where)
    allowed = set(docs)

    def read_ranges(rs):
        out = []
        for r in rs:
            if r["doc"] not in allowed:
                continue
            L = layer_of(r["doc"], r.get("layer"))
            if L is None:
                continue
            if r.get("span"):
                a, b = r["span"]
                out.append((L, max(0, L.index_at(a) - 2), min(len(L.keys), L.index_at(b) + 1)))
            else:
                out.append((L, 0, len(L.keys)))
        return out

    scopes = []
    if rows:
        scopes.append(("what you read last", read_ranges(rows[-1:])))
        scopes.append(("what you read recently", read_ranges(rows[-extent.RECENT:-1])))
        read_docs = list(dict.fromkeys(r["doc"] for r in rows if r["doc"] in allowed))
        scopes.append(("documents you have read", [(L, 0, len(L.keys)) for L in map(layer_of, read_docs) if L]))
    # every document named: only those that have the opening's longest word, to keep it quick
    longest = max(extent.query_keys(start) or [""], key=len)
    rest = []
    for d in docs:
        content = m.state.documents.get(d)
        layer = m.state.primary_layer(content) if content else None
        if layer is None and not view:
            continue
        if layer is not None and layer.id not in cache and len(docs) > 1:
            if longest and longest not in m.objects.get_text(layer.text).lower():
                continue
        L = layer_of(d)
        if L:
            rest.append((L, 0, len(L.keys)))
    scopes.append((f"{where or 'the matter'}" if where != "last" else "the document you read last", rest))
    scopes = [(n, r) for n, r in scopes if r]
    try:
        res = extent.locate(scopes, start, end, paras, item, pick, section)
    except extent.ExtentError as e:
        raise PageError(str(e))
    if res.get("status") == "found":
        L, (a, b) = res.pop("layer"), res["span"]
        res["loc"] = {"doc": L.doc, "layer": L.layer, "select": {"char": [a, b]}, "quote": locators.make_quote(L.text, a, b)}
        res["name"] = L.name
    return res


def _words_of(text: str, n: int, tail=False) -> str:
    ws = text.split()
    return " ".join(ws[-n:] if tail else ws[:n])


def range_ref(m: Matter, where: str, start: int, end: int, layer_id: str | None = None) -> dict:
    """A locator for characters ``start``–``end`` of a document's text (its
    primary layer, or ``layer_id``): what a script that sliced the text
    already knows. ``where`` is a doc locator, hash prefix or file name; a
    name shared by identical copies is the first copy."""
    docs = _docs_for(m, where)
    texts = {}
    for d in docs:
        content = m.state.documents.get(d)
        layers = m.state.layers.get(content, []) if content else []
        layer = next((l for l in layers if l.id == layer_id), None) if layer_id else \
            (m.state.primary_layer(content) if content else None)
        if layer is not None:
            texts.setdefault(m.objects.get_text(layer.text), (d, layer))
    if not texts:
        raise PageError(f"no text for {where!r}")
    if len(texts) > 1:
        names = "; ".join(_describe(m, d) for d in docs[:10])
        raise PageError(f"{where!r} names {len(docs)} documents with different text; give a hash prefix: {names}")
    text, (doc, layer) = next(iter(texts.items()))
    if not (0 <= start < end <= len(text)):
        raise PageError(f"characters {start}–{end} are outside {_doc_name(m, doc)} (its text has {len(text)})")
    return locators.char_locator(doc, layer.id, text, start, end)


def locate(m: Matter, row: dict) -> tuple[list | None, dict]:
    """The passage a row names (add_passages has the ways to name one): its
    locators, or None when it isn't clear which passage is meant, and the
    answer, with the candidates then."""
    if "loc" in row or "locs" in row:
        return row.get("locs") or [row["loc"]], {"status": "found"}
    if "start" in row and "end" in row:
        return [range_ref(m, row.get("doc") or row["in"], int(row["start"]), int(row["end"]), row.get("layer"))], {"status": "found"}
    if "words" in row:
        ws = row["words"] if isinstance(row["words"], list) else [row["words"]]
        return find_words(m, row.get("in"), ws), {"status": "found"}
    res = find_passage(m, row.get("in"), row["from"], row.get("to"), row.get("paras"),
                       bool(row.get("item")), row.get("pick"), section=bool(row.get("section")))
    return ([res["loc"]] if res.get("status") == "found" else None), res


def add_passages(m: Matter, path: Path, rows: list[dict], replace=False, dry_run=False) -> list[dict]:
    """``page ref add --batch``: one reference per row, each one of

    - ``{"id", "from", "to"|"paras"|"item"|"section", "in", "pick"}``: found
      from roughly its words (find_passage);
    - ``{"id", "doc", "start", "end"}``: a range of the document's text, as a
      script that sliced it knows it (``"layer"`` optional);
    - ``{"id", "in", "words"}``: the exact words; ``{"id", "loc"}``: a locator.

    Other keys (a ``"note"``) are kept in the answer. Each row's answer comes
    back in order, with the range found (``doc``, ``layer``, ``start``,
    ``end``) and its first and last words; rows that need a choice or failed
    are left out of the page."""
    out = []
    for row in rows:
        rid = row.get("id")
        extra = {k: v for k, v in row.items() if k in ("note", "date", "who")}
        try:
            if not isinstance(rid, str) or not literate.ID.match(rid):
                # caught in a dry run too, not first when the rows are added
                raise PageError(f"bad id {rid!r}: use lowercase letters, digits and hyphens")
            locs, res = locate(m, row)
            if locs and not dry_run:
                add_ref(m, path, rid, locs, replace or bool(row.get("replace")))
            if locs and len(locs) == 1 and isinstance(locs[0], dict) and "char" in (locs[0].get("select") or {}):
                L = locs[0]
                q = (L.get("quote") or {}).get("exact") or ""
                res = {**res, "doc": L["doc"], "layer": L["layer"], "start": L["select"]["char"][0],
                       "end": L["select"]["char"][1], "words": len(q.split()),
                       "starts": _words_of(q, 6), "ends": _words_of(q, 6, tail=True)}
            out.append({"id": rid, **{k: v for k, v in res.items() if k != "loc"}, **extra,
                        **({"written": True} if locs and not dry_run else {})})
        except (PageError, KeyError, ValueError) as e:
            out.append({"id": rid, "status": "error", **extra,
                        "error": str(e) if isinstance(e, PageError) else f"row needs {e}"})
    return out


def brief(r: dict) -> dict:
    """One short line for a row that went as expected: id, length, first and last words."""
    if r.get("status") != "found":
        return r
    out = {"id": r.get("id"), "ok": True}
    for k in ("words", "starts", "ends", "found_in"):
        if r.get(k) or (k in r.get("preview", {}) and r["preview"][k]):
            out[k] = r.get(k) or r["preview"][k]
    pv = r.get("preview") or {}
    if pv.get("page_break"):
        out["page_break"] = True
    if pv.get("copies"):
        out["copies"] = len(pv["copies"])
    return out


CHECK_SHOWN = 40           # documents listed under a check; the rest are a re-run of the search away


def checked_html(page: Page, r: Resolved) -> tuple[str, str]:
    """What a claim was checked against: the search, how much it covered, how
    many documents it found, how many of them were read (from the read log,
    readlog.py, where there is one: not the author's say-so), the passages
    tools proposed as going against the claim and how each was judged, and
    each document, openable, with a snippet of its first hit. A badge at the
    claim, and a <details> after its paragraph."""
    from . import metadocs, readlog
    ref, h, items = page.refs[r.id], r.search["header"], r.search["items"]
    cov, n = h.get("coverage") or {}, len(items)
    absent = bool(ref.get("absent"))
    mark_word = "may be it" if absent else "against"
    against = {}
    for a in ref.get("against") or []:
        against.setdefault(locators.parse(a["loc"], page.m.objects)["doc"], []).append(a)
    not_against = {}
    for a in ref.get("not_against") or []:
        not_against.setdefault(locators.parse(a["loc"], page.m.objects)["doc"], []).append(a)
    proposals = {}
    for p in literate.judgments(page.m, ref):
        proposals.setdefault(locators.parse(p["loc"], page.m.objects)["doc"], []).append(p)
    unjudged = sum(1 for ps in proposals.values() for p in ps if not p["judged"])

    # one row per item, however many copies (the same email in two mailboxes, a letter and its attachments)
    by_doc = dict(zip(r.search["docs"], items))
    try:
        units = [[locators.parse(x["loc"], page.m.objects)["doc"] for x in u["docs"]]
                 for u in metadocs.regroup(page.m, items, "copies")]
        units = [[d for d in u if d in by_doc] or u for u in units]
    except (metadocs.MetaError, KeyError, ValueError):
        units = [[d] for d in r.search["docs"]]

    # what was read: from the read log (a copy read is read), else the author's account
    logged = readlog.exists(page.m)
    log = readlog.reads(page.m) if logged else {}
    dumped = readlog.reads(page.m, bulk=True) if logged else {}

    def spans(d):
        out = []
        for hit in (by_doc.get(d) or {}).get("hits") or []:
            loc = hit.get("loc") or {}
            if isinstance(loc, dict) and "char" in (loc.get("select") or {}):
                out.append((loc.get("layer"), *loc["select"]["char"]))
        for p in proposals.get(d, []):
            pl = locators.parse(p["loc"], page.m.objects)
            if "char" in (pl.get("select") or {}):
                out.append((pl.get("layer"), *pl["select"]["char"]))
        return out
    unit_read = [any(readlog.read_doc(log, d, spans(d)) for d in u) for u in units] if logged else [None] * len(units)
    n_read = sum(len(u) for u, ok in zip(units, unit_read) if ok)
    unit_dumped = [not ok and any(d in dumped for d in u) for u, ok in zip(units, unit_read)] if logged else [False] * len(units)
    n_dumped = sum(len(u) for u, x in zip(units, unit_dumped) if x)

    claimed = ref.get("read")
    if logged:
        read_part = (f"read all {n}" if n_read >= n else f"{n_read} of {n} read") if n else "nothing found"
        if n_dumped:
            read_part += f", {n_dumped} more only in a bulk dump"
        if claimed == "all" and n_read < n or isinstance(claimed, int) and claimed > n_read:
            read_part += f" (the author says {claimed})"
    elif claimed == "all" or (isinstance(claimed, int) and claimed >= n):
        read_part = f"read all {n} (by the author's account)" if n else "nothing found"
    elif isinstance(claimed, int):
        read_part = f"read {claimed} of {n} (by the author's account)"
    else:
        read_part = f"{n} mention it, not read" if absent else "not read for contrary statements"
        if not n:
            read_part = "nothing found"
    if absent:
        judged = f"{len(against)} may be it" if against else ("none is it" if n else "")
    else:
        judged = f"{len(against)} against" if against else ("none against" if n or proposals else "")
    if against and not n:
        judged += ", found otherwise"
    verdict = read_part + (f": {judged}" if judged else "")
    if unjudged:
        verdict += f"; {unjudged} proposed as against, not judged"

    unsearched = (cov.get("documents") or 0) - (cov.get("searched") or 0)
    scope = (f"over {cov.get('searched')} of {cov.get('documents')} documents"
             + (f" ({unsearched} without searchable text)" if unsearched else "")) if cov else ""

    def judgments_html(d):
        def shown_with_proposal(a):          # a judgment of a proposal is shown with the proposal
            here = literate._place(page.m, a["loc"])
            return any(literate._overlaps(here, literate._place(page.m, p["loc"])) for p in proposals.get(d, []))
        out = "".join(f' <span class="adhoc-check-why">{mark_word}: {html.escape(a.get("why") or "")}</span>'
                      for a in against.get(d, []) if not shown_with_proposal(a))
        out += "".join(f' <span class="adhoc-check-not">not {mark_word}: {html.escape(a.get("why") or "")}</span>'
                       for a in not_against.get(d, []) if not shown_with_proposal(a))
        for p in proposals.get(d, []):
            who = f" ({html.escape(p['speaker'])})" if p.get("speaker") else ""
            state = ({"against": f'judged {mark_word}', "not": f"judged not {mark_word}"}[p["judged"]]
                     + (f": {html.escape(p['why'])}" if p.get("why") else "")) if p["judged"] else "not judged"
            cls = "adhoc-check-open" if not p["judged"] else "adhoc-check-proposed"
            out += (f'<br><span class="{cls}">proposed: {html.escape(p.get("stance") or "against")}{who}, '
                    f'<a href="loc:{html.escape(p["loc"])}">the passage</a> — {state}</span>')
        return out

    order = sorted(range(len(units)), key=lambda k: (not any(d in against for d in units[k]),
                                                     not any(not p["judged"] for d in units[k] for p in proposals.get(d, [])),
                                                     not any(d in proposals for d in units[k]), k))
    rows = []
    for k in order[:CHECK_SHOWN]:
        u = units[k]
        d = next((d for d in u if d in against), next((d for d in u if d in proposals), u[0]))
        it = by_doc.get(d) or {}
        hit = (it.get("hits") or [{}])[0]
        loc = locators.format(hit["loc"]) if hit.get("loc") else it.get("loc", "doc:" + d)
        info = it.get("doc") or {}
        holders = list(dict.fromkeys(c for x in u for c in [((by_doc.get(x) or {}).get("doc") or {}).get("custodian")] if c))
        label = " · ".join(x for x in (info.get("subject") or info.get("title") or info.get("name") or d[:19],
                                       (info.get("date") or "")[:10], ", ".join(holders)) if x)
        copies = f' <span class="adhoc-mark">({len(u)} copies)</span>' if len(u) > 1 else ""
        was_read = unit_read[k]
        readmark = ('' if was_read is None else ' <span class="adhoc-read">read</span>' if was_read
                    else ' <span class="adhoc-unread">only in a bulk dump</span>' if unit_dumped[k]
                    else ' <span class="adhoc-unread">not read</span>')
        snip = (hit.get("snippet") or {}).get("text") or ""
        marks = "".join(judgments_html(x) for x in u)
        cls = ' class="adhoc-against"' if any(x in against for x in u) else ""
        rows.append(f'<li data-locator="{html.escape(loc)}"{cls}>'
                    f'<a href="loc:{html.escape(loc)}">{html.escape(label)}</a>{copies}{readmark}{marks}'
                    f'<br><span class="adhoc-snippet" data-snippet="{html.escape(loc)}">{html.escape(snip)}</span></li>')
    shown_n = len(units)
    found = set(r.search["docs"])
    for d in dict.fromkeys([*against, *proposals]):        # judged or proposed, but found some other way
        if d in found:
            continue
        loc = (against.get(d) or proposals.get(d))[0]["loc"]
        info = page.doc_meta(d)
        label = " · ".join(x for x in (info.get("title") or info.get("name") or d[:19], (info.get("date") or "")[:10]) if x)
        rows.insert(0, f'<li data-locator="{html.escape(loc)}"{" class=\"adhoc-against\"" if d in against else ""}>'
                       f'<a href="loc:{html.escape(loc)}">{html.escape(label)}</a>{judgments_html(d)} '
                       f'<span class="adhoc-mark">(not found by this search)</span>'
                       f'<br><span class="adhoc-snippet" data-snippet="{html.escape(loc)}"></span></li>')
    more = (f'<p class="adhoc-mark">{shown_n - CHECK_SHOWN} more: <code>search {html.escape(json.dumps(h["query"], ensure_ascii=False))}</code></p>'
            if shown_n > CHECK_SHOWN else "")
    items_note = f" ({shown_n} once copies are folded)" if shown_n != n else ""
    read_note = ('<p class="adhoc-mark">“Read” is from the read log: what <code>text</code> showed the author, '
                 'whole or in passages that cover the hits, one at a time. A script dumping many documents to '
                 'files at once is a bulk dump, not a reading. Reading done some other way isn\'t in it.</p>'
                 if logged else "")
    note = f'<p class="adhoc-check-note">{html.escape(ref["note"])}</p>' if ref.get("note") else ""
    stale = ' <span class="adhoc-mark">(finds other documents now: see page check)</span>' if r.status == "re-anchored" else ""
    cls = " adhoc-check-against" if against else " adhoc-check-pending" if unjudged else ""
    badge = (f'<a class="adhoc-check-badge{cls}" href="#adhoc-check-{r.id}" '
             f'title="what this was checked against">checked: {n} document{"s" * (n != 1)}, {verdict}{stale}</a>')
    block = (f'<details class="adhoc-check" id="adhoc-check-{r.id}" data-ref="{r.id}"><summary>the search: '
             f'<code>{html.escape(h["query"])}</code>, {scope}{items_note}</summary>'
             f'{note}{read_note}<ol data-sequence>{"".join(rows)}</ol>{more}</details>')
    return badge, block


def listed_rows(page: Page, r: Resolved) -> dict:
    """A list reference's documents as rows (``<li>``s) that open them, each with
    its why and the documents it covers; with the count, the covered count,
    the list's title, the point's text and a note on any not shown."""
    h, items = r.listing["header"], r.listing["items"]
    point = r.listing["point"]
    ptext = next((p["text"] for p in h.get("points", []) if p["id"] == point), None) if point else None
    covered = sum(len(it.get("children", [])) for it in items)
    rows = []
    for it in items[:CHECK_SHOWN]:
        d = locators.parse(it["loc"], page.m.objects)["doc"]
        info = page.doc_meta(d)
        f = it.get("fields") or {}
        label = " · ".join(x for x in (f.get("event") or info.get("subject") or info.get("title") or info.get("name") or d[:19],
                                       str(f.get("date") or info.get("date") or "")[:10], info.get("custodian") or "") if x)
        why = f'<br><span class="adhoc-list-why">{html.escape(f["why"])}</span>' if f.get("why") else ""
        kids = it.get("children", [])
        under = (f' <span class="adhoc-mark">(+{len(kids)}: ' + ", ".join(sorted({c.get("reason") or "covered" for c in kids}))
                 + ")</span>") if kids else ""
        rows.append(f'<li data-locator="{html.escape(it["loc"])}"><a href="loc:{html.escape(it["loc"])}">{html.escape(label)}</a>'
                    f'{under}{why}</li>')
    n = len(items)
    more = f'<p class="adhoc-mark">{n - CHECK_SHOWN} more: view list {html.escape(str(page.refs[r.id]["list"]))}</p>' if n > CHECK_SHOWN else ""
    return {"rows": rows, "n": n, "covered": covered, "title": h.get("title") or str(page.refs[r.id]["list"]),
            "point": ptext, "more": more, "total": f"{n} document{'s' * (n != 1)}" + (f" (+{covered} covered)" if covered else "")}


def listed_html(page: Page, r: Resolved) -> tuple[str, str]:
    """The documents behind a point, beyond the one or two the prose cites:
    a list file's items (or one key-set point's), each openable, with its why
    and the documents it covers."""
    x = listed_rows(page, r)
    rows, ptext, more, total, title = x["rows"], x["point"], x["more"], x["total"], html.escape(x["title"])
    badge = (f'<a class="adhoc-check-badge adhoc-list-badge" href="#adhoc-list-{r.id}" title="the documents behind this">'
             f'{total} behind this</a>')
    block = (f'<details class="adhoc-check adhoc-list" id="adhoc-list-{r.id}" data-ref="{r.id}"><summary>'
             f'{title}' + (f': {html.escape(ptext)}' if ptext else "") + f' — {total}</summary>'
             f'<ol data-sequence>{"".join(rows)}</ol>{more}</details>')
    return badge, block


def cluster_title(page: Page, d, r: Resolved) -> str:
    """A cluster's title: its own, else the key-set point's, else the list's."""
    if d.opts.get("title"):
        return d.opts["title"]
    if r.status == "broken" or r.kind != "list":
        return d.id
    x = listed_rows(page, r)
    return x["point"] or x["title"]


def cluster_html(page: Page, d, r: Resolved, err, opening: bool) -> str:
    """One end of a cluster card (#94): the opening has the title and starts
    the description, which is the page's own prose up to the ``:::``; the
    closing ends it and puts the documents after it, folded behind their
    count, so an overview shows a few groups and not every document."""
    rid = html.escape(d.id)
    if opening:
        return (f'<section class="adhoc-cluster" id="adhoc-cluster-{rid}" data-ref="{rid}">'
                f'<h3 class="adhoc-cluster-title">{html.escape(cluster_title(page, d, r))}</h3>'
                f'<div class="adhoc-cluster-desc">')
    if err:
        return f'</div>{broken_html(d.id, err)}</section>'
    x = listed_rows(page, r)
    return (f'</div><details class="adhoc-cluster-docs" data-ref="{rid}"><summary>{x["total"]}</summary>'
            f'<ol data-sequence>{"".join(x["rows"])}</ol>{x["more"]}</details></section>')


def add_list_ref(m: Matter, path: Path, rid: str, list_file: str, point=None, replace=False) -> dict:
    """A list reference: a list file, or one point of a key set."""
    if not literate.ID.match(rid):
        raise PageError(f"bad id {rid!r}: use lowercase letters, digits and hyphens")
    source = Path(path).read_text(encoding="utf-8")
    _, refs, _, _ = literate.split(source)
    if any(r["id"] == rid for r in refs) and not replace:
        raise PageError(f"reference {rid} exists; pass --replace")
    f = Path(list_file).resolve()
    try:
        rel = str(f.relative_to(Path(m.workspace).resolve()))
    except ValueError:
        rel = str(f)
    ref = {"id": rid, "list": rel, **({"point": point} if point else {})}
    r = literate.resolve(m, ref)
    if r.status == "broken":
        raise PageError(r.error)
    refs = [x for x in refs if x["id"] != rid] + [ref]
    Path(path).write_text(literate.replace_refs(source, refs), encoding="utf-8", newline="\n")
    return {"id": rid, "list": rel, "point": point, "documents": len(r.listing["docs"])}


def add_worksheet_ref(m: Matter, path: Path, rid: str, file: str, replace=False) -> dict:
    """A reference to a worksheet file (worksheet.py)."""
    if not literate.ID.match(rid):
        raise PageError(f"bad id {rid!r}: use lowercase letters, digits and hyphens")
    source = Path(path).read_text(encoding="utf-8")
    _, refs, _, _ = literate.split(source)
    if any(r["id"] == rid for r in refs) and not replace:
        raise PageError(f"reference {rid} exists; pass --replace")
    p = Path(file)
    if p.exists():
        p = p.resolve()
        file = str(p.relative_to(m.workspace.resolve())) if p.is_relative_to(m.workspace.resolve()) else str(p)
    ref = {"id": rid, "worksheet": file}
    r = literate.resolve(m, ref)
    if r.status == "broken":
        raise PageError(r.error)
    Path(path).write_text(literate.replace_refs(source, [x for x in refs if x["id"] != rid] + [ref]), encoding="utf-8", newline="\n")
    return ref


def propose(m, query: str) -> list[dict]:
    """Passages that go against the claim a query describes, as the dispute
    tools read them (dispute.py, one side): sentences that make the claim
    and deny it, doubt it, or report it to reject it. Proposals, for the
    author to judge; originals only, not their copies."""
    from . import dispute
    try:
        res = dispute.dispute(m, [dispute.side("claim", query=query)])
    except Exception:            # a query the dispute tools can't use: nothing proposed
        return []
    out = []
    for st in res["statements"]:
        if st.get("copy_of") or not str(st.get("camp") or "").startswith("not "):
            continue
        out.append({"loc": st["loc"], "stance": st["stance"],
                    **({"speaker": st["speaker_name"]} if st.get("speaker_name") else {})})
    return out


def add_search_ref(m: Matter, path: Path, rid: str, query: str, where=None, against=(), read=None, note=None,
                   replace=False, absent=False, not_against=()) -> dict:
    """A search reference: the search a claim was checked against, its
    documents now, the passages tools propose as going against it, and the
    passages the author judged to go against it, or not."""
    if not literate.ID.match(rid):
        raise PageError(f"bad id {rid!r}: use lowercase letters, digits and hyphens")
    source = Path(path).read_text(encoding="utf-8")
    _, refs, _, _ = literate.split(source)
    if any(r["id"] == rid for r in refs) and not replace:
        raise PageError(f"reference {rid} exists; pass --replace")
    ref = {"id": rid, "search": query, **({"where": where} if where else {})}
    try:
        header, items = literate.run_search(m, ref)
    except (locators.LocatorError, ValueError) as e:
        raise PageError(str(e))
    ref["docs"] = [locators.parse(it["loc"], m.objects)["doc"] for it in items]
    def judged(pairs, flag):
        out = []
        for loc, why in pairs:
            try:
                r = locators.resolve(m, loc if loc.lstrip().startswith("{") or "#" in loc else "doc:" + loc.removeprefix("doc:"))
            except (locators.LocatorError, ValueError) as e:
                raise PageError(f"{flag} takes a locator: a search hit's loc (string or JSON, whole) or a document "
                                f"hash; {loc[:60]!r} isn't one ({e})")
            if r["status"] == "broken":
                raise PageError(f"{flag} locator is broken: {r.get('error')}")
            out.append({"loc": locators.format(r["loc"]), **({"why": why} if why else {})})
        return out
    marks = judged(against, "--against")
    if marks:
        ref["against"] = marks
    nots = judged(not_against, "--not-against")
    if nots:
        ref["not_against"] = nots
    if not absent:
        proposed = propose(m, query)
        if proposed:
            ref["proposed"] = proposed
    if read is not None:
        ref["read"] = read
    if absent:
        ref["absent"] = True
    if note:
        ref["note"] = note
    refs = [r for r in refs if r["id"] != rid] + [ref]
    Path(path).write_text(literate.replace_refs(source, refs), encoding="utf-8", newline="\n")
    open_ = [j for j in literate.judgments(m, ref) if not j["judged"]]
    return {"id": rid, "search": query, "documents": len(ref["docs"]), "coverage": header.get("coverage"),
            "against": len(marks), "not_against": len(nots), "read": read, **({"absent": True} if absent else {}),
            **({"proposed_not_judged": [{k: j[k] for k in ("loc", "stance", "speaker") if k in j} for j in open_]}
               if open_ else {})}


def judge_ref(m: Matter, path: Path, rid: str, loc: str, verdict: str, why: str) -> dict:
    """Judge one passage of a search reference (one proposed, or any other):
    ``against`` the claim, or ``not`` against it, with why. A later judgment
    of the same place replaces an earlier one."""
    if verdict not in ("against", "not"):
        raise PageError("a judgment is against or not")
    if not why:
        raise PageError("say why (--why): it is shown with the judgment")
    source = Path(path).read_text(encoding="utf-8")
    _, refs, _, _ = literate.split(source)
    ref = next((r for r in refs if r["id"] == rid), None)
    if not ref or "search" not in ref:
        raise PageError(f"no search reference {rid} (page ref search)")
    try:
        r = locators.resolve(m, loc if loc.lstrip().startswith("{") or "#" in loc else "doc:" + loc.removeprefix("doc:"))
    except (locators.LocatorError, ValueError) as e:
        raise PageError(f"not a locator: {loc[:60]!r} ({e})")
    if r["status"] == "broken":
        raise PageError(f"locator is broken: {r.get('error')}")
    mark = {"loc": locators.format(r["loc"]), "why": why}
    here = literate._place(m, mark["loc"])
    for key in ("against", "not_against"):
        ref[key] = [x for x in ref.get(key) or [] if not literate._overlaps(here, literate._place(m, x["loc"]))]
        if not ref[key]:
            ref.pop(key)
    ref.setdefault("against" if verdict == "against" else "not_against", []).append(mark)
    Path(path).write_text(literate.replace_refs(source, refs), encoding="utf-8", newline="\n")
    open_ = [j for j in literate.judgments(m, ref) if not j["judged"]]
    return {"id": rid, "judged": verdict, "loc": mark["loc"], "proposed_not_judged": len(open_)}


def add_ref(m: Matter, path: Path, rid: str, locs: list, replace=False) -> dict:
    """Add a reference made from locators (several make an elided quotation),
    with layer and quote fingerprints taken from the store."""
    if not literate.ID.match(rid):
        raise PageError(f"bad id {rid!r}: use lowercase letters, digits and hyphens")
    source = Path(path).read_text(encoding="utf-8")
    _, refs, _, _ = literate.split(source)
    if any(r["id"] == rid for r in refs) and not replace:
        raise PageError(f"reference {rid} exists; pass --replace")
    from . import metadocs
    if len(locs) == 1 and metadocs.is_ref(locs[0]):          # a metadocument, cited as a whole
        try:
            u = metadocs.Units(m)
            d = u.describe(locs[0])
            ref = {"id": rid, "meta": d["ref"], "docs": u.docs(d["ref"])}
        except metadocs.MetaError as e:
            raise PageError(str(e))
        refs = [r for r in refs if r["id"] != rid] + [ref]
        Path(path).write_text(literate.replace_refs(source, refs), encoding="utf-8", newline="\n")
        return ref
    parts = []
    for s in locs:
        if metadocs.is_ref(s):
            raise PageError("a metadocument is a reference of its own; it can't be part of an elided quotation")
        from .received import NAMES, resolve_name
        if isinstance(s, str) and s.startswith(NAMES):          # the document (and pages) they name
            s = resolve_name(m, s)[0]["loc"]
        r = locators.resolve(m, s if isinstance(s, dict) else (s if s.lstrip().startswith("{") else "doc:" + s.removeprefix("doc:")))
        if r["status"] == "broken":
            raise PageError(f"locator is broken: {r.get('error')}")
        parts.append(r["loc"])
    first = parts[0]
    sel = first.get("select") or {}
    if "char" in sel:
        layer = m.state.layer(first["layer"])
        text = m.objects.get_text(layer.text)
        for p in parts:
            if p["doc"] != first["doc"] or p.get("layer") != first["layer"] or "char" not in (p.get("select") or {}):
                raise PageError("parts of one reference must be text ranges in the same document and layer")
        spans = [tuple(p["select"]["char"]) for p in parts]
        if spans != sorted(spans) or any(b[0] < a[1] for a, b in zip(spans, spans[1:])):
            raise PageError("parts must be in order and not overlap")
        if len(parts) == 1:
            ref = {"id": rid, "doc": first["doc"], "layer": first["layer"], "select": {"char": list(spans[0])},
                   "quote": locators.make_quote(text, *spans[0])}
        else:
            ref = {"id": rid, "doc": first["doc"], "layer": first["layer"],
                   "parts": [{"select": {"char": list(sp)}, "quote": locators.make_quote(text, *sp)} for sp in spans]}
    elif "cells" in sel:
        if len(parts) > 1:
            raise PageError("only text ranges can be elided")
        ref = {"id": rid, "doc": first["doc"], "layer": first["layer"], "select": sel, "quote": first["quote"]}
    elif "bytes" in sel:
        if len(parts) > 1:
            raise PageError("only text ranges can be elided")
        ref = {"id": rid, "doc": first["doc"], "select": sel, "quote": first["quote"]}
    else:
        if len(parts) > 1:
            raise PageError("only text ranges can be elided")
        ref = {"id": rid, "doc": first["doc"], **({"select": sel} if sel else {})}
    refs = [r for r in refs if r["id"] != rid] + [ref]
    Path(path).write_text(literate.replace_refs(source, refs), encoding="utf-8", newline="\n")
    return ref


def add_interp_ref(m: Matter, path: Path, rid: str, name: str, ptr: str | None = None, replace=False) -> dict:
    """Add a reference to an interpretation (or the value at ``ptr`` in its
    JSON output), fingerprinted by the output's hash."""
    from . import interp
    if not literate.ID.match(rid):
        raise PageError(f"bad id {rid!r}: use lowercase letters, digits and hyphens")
    source = Path(path).read_text(encoding="utf-8")
    _, refs, _, _ = literate.split(source)
    if any(r["id"] == rid for r in refs) and not replace:
        raise PageError(f"reference {rid} exists; pass --replace")
    rec = interp.load(m, name)
    interp.value_of(m, rec, ptr)
    ref = {"id": rid, "interp": name, "output": rec["output"]["sha256"], **({"ptr": ptr} if ptr else {})}
    refs = [r for r in refs if r["id"] != rid] + [ref]
    Path(path).write_text(literate.replace_refs(source, refs), encoding="utf-8", newline="\n")
    return ref


def update_refs(m: Matter, path: Path) -> list[dict]:
    """Rewrite re-anchored references in place. Returns what changed."""
    source = Path(path).read_text(encoding="utf-8")
    _, refs, _, _ = literate.split(source)
    changed, new_refs = [], []
    for ref in refs:
        r = literate.resolve(m, ref)
        if r.status == "re-anchored" and r.new:
            new_refs.append(r.new)
            changed.append({"id": ref["id"], "new": r.new})
        else:
            new_refs.append(ref)
    if changed:
        Path(path).write_text(literate.replace_refs(source, new_refs), encoding="utf-8", newline="\n")
    return changed


def cited_docs(page: Page) -> list[tuple[str, list[str]]]:
    """The documents a page quotes, cites or links to, in the order the prose
    first does, each with the reference IDs that name it. References the
    prose doesn't use are left out (``page check`` reports them)."""
    out = {}
    for d in literate.directives(page.prose):
        ref = page.refs.get(d.id)
        if ref and ref.get("interp"):              # an interpretation: the documents it reads
            r = page.resolved(d.id)
            docs = [i["doc"] for i in r.interp["inputs"]] if r.interp else []
        elif ref and ref.get("meta"):              # a metadocument: each of its documents
            r = page.resolved(d.id)
            docs = r.meta["docs"] if r.meta else []
        elif ref and ref.get("worksheet"):         # a worksheet: each document it takes a number from
            r = page.resolved(d.id)
            docs = list(dict.fromkeys(x.doc for x in r.worksheet.rows)) if r.worksheet else []
        elif ref and ref.get("doc"):
            docs = [locators.parse({"doc": ref["doc"]}, page.m.objects)["doc"]]
        else:
            continue
        for doc in docs:
            ids = out.setdefault(doc, [])
            if d.id not in ids:
                ids.append(d.id)
    return list(out.items())
