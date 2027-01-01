"""Showing a worksheet (worksheet.py): in a page, as marked-up pages, and as an Excel file.

``::worksheet{#id}`` is the ledger: each result with its formula and the
arithmetic written out, the checks, every number with a picture of its line,
and what became of every other amount in the covered pages.

``::worksheet{#id as=pages}`` is the overlay: the documents' own pages, a box
around each number, and beside it in the margin what it was read as and what
was done with it, with a running total like an adding machine's tape.

The Excel file has the same numbers and live formulas, so the math can be
redone, and changed, without adhocdocs.
"""

import html
from dataclasses import dataclass, field

from . import locators
from .worksheet import Calc, Row, Spot, Worksheet, exact, overlap, select, show, show_read

DPI = 130
MARGIN = 236                    # points beside a page drawn 612 wide
PAGES = 60                      # pages drawn at most; what's past them is said
COLORS = ["#1f5fbf", "#b3491b", "#1b7f5a", "#8a3ea8", "#9a6b00", "#0b7c8c", "#a8325e", "#55631a"]
GREY, RED, AMBER = "#8a8f98", "#c62828", "#a86400"
NOTE_SIZE = 8.2


@dataclass
class Sheet:
    """A page drawn with its margin: a PNG, and where on it each number is (fractions), for links."""
    doc: str
    page: int
    png: bytes
    links: list = field(default_factory=list)       # ([x0, y0, x1, y1], locator, title)
    width: float = 0            # points, with the margin
    height: float = 0
    says: list = field(default_factory=list)        # the margin's words, for a reader of the text


def colors(ws: Worksheet) -> dict[str, str]:
    kinds = list(dict.fromkeys(r.category for r in ws.ordered(ws.rows)))
    return {k: COLORS[i % len(COLORS)] for i, k in enumerate(kinds)}


# -- pages as pictures ---------------------------------------------------------------------------------

class Pictures:
    """The documents' pages, each rendered once."""

    def __init__(self, m):
        self.m, self.pdfs, self.pages = m, {}, {}

    def has(self, doc) -> bool:
        from .quoting import paginated
        return paginated(self.m, doc)

    def page(self, doc, n):
        import numpy as np
        import pymupdf
        if (doc, n) not in self.pages:
            if doc not in self.pdfs:
                from .produce import pages_for
                self.pdfs[doc] = pages_for(self.m, doc)[0]
            pg = self.pdfs[doc][n - 1]
            k = 612 * DPI / 72 / pg.rect.width
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(k, k), colorspace=pymupdf.csRGB, alpha=False)
            if len(self.pages) > 8:
                self.pages.pop(next(iter(self.pages)))
            self.pages[doc, n] = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * 3] \
                .reshape(pix.height, pix.width, 3)
        return self.pages[doc, n]

    def strip(self, ws: Worksheet, r: Row) -> bytes | None:
        """The number's line, cut from the page, with the number tinted."""
        if not r.page or not self.has(r.doc):
            return None
        a = self.page(r.doc, r.page)
        h, w = a.shape[:2]
        mine = [g["box"] for g in ws.words(r.layer, r.span) if g["page"] == r.page]
        row, over = ws.layout(r.layer).beside(ws.words(r.layer, r.span))
        line = [g["box"] for g in row] + mine
        # a tilted line needs all its words' height; a form's box is known by the label printed over it
        top, bottom = min(b[1] for b in line), max(b[3] for b in line)
        pad = 0.35 * (max(b[3] for b in mine) - min(b[1] for b in mine))
        if over:
            top = min(top, *(g["box"][1] for g in over))
        x0, x1 = min(b[0] for b in line) - .01, max(b[2] for b in line) + .01
        # room for the picture's own words: a lone number still shows what's around it
        x0, x1 = max(0, min(x0, mine[0][0] - .25)), min(1, max(x1, mine[-1][2] + .05))
        y0, y1 = max(0, top - pad), min(1, bottom + pad)
        X0, X1, Y0, Y1 = int(x0 * w), int(x1 * w), int(y0 * h), int(y1 * h) + 1
        cut = a[Y0:Y1, X0:X1].copy()
        for b in mine:
            bx = slice(max(0, int(b[1] * h) - Y0), int(b[3] * h) - Y0 + 1), slice(max(0, int(b[0] * w) - X0 - 2), int(b[2] * w) - X0 + 3)
            cut[bx] = (cut[bx] * [1, .87, .35]).astype("uint8")
        return _png(cut)


def _png(a) -> bytes:
    import pymupdf
    h, w = a.shape[:2]
    return pymupdf.Pixmap(pymupdf.csRGB, w, h, a.tobytes(), False).tobytes("png")


# -- the overlay ---------------------------------------------------------------------------------------

def _use_lines(ws: Worksheet, r: Row) -> list[str]:
    """What was done with a number, a line for each calculation it is in."""
    out = []
    titles = {c.name: c for c in ws.calcs}
    for name, how in r.uses:
        if how == "check":
            if "compared in a check" not in out:
                out.append("compared in a check")
            continue
        c = titles[name]
        if r.id in c.running and len(c.rows) > 1:
            out.append(f"{how} {c.title}: {show(c.running[r.id], c.value.unit)} so far")
        else:
            out.append(f"{how} {c.title}" if how in "+−" else f"{how} in {c.title}")
    return out or ["not used in a calculation"]


def _notes(ws: Worksheet, r: Row) -> list[tuple[str, str, bool]]:
    """A number's margin note: (text, color, bold) lines."""
    ink, ocr = "#222222", r.conf is not None or r.typed
    titles = {c.name: c.title for c in ws.calcs}
    lines = [(f"{r.id}   {'read as ' if ocr or r.corrected else ''}{show_read(r.value, r.unit)}", ink, True)]
    if r.typed:
        lines.append(("by your agent, from the picture: OCR lost it", AMBER, False))
    elif r.corrected:
        lines.append((f"corrected: the text says {r.printed}", AMBER, False))
    elif r.unsure:
        lines.append(("OCR unsure: compare with the page", AMBER, False))
    what = r.label or r.category
    if what and [what.lower()] != [titles.get(n, "").lower() for n, _ in r.uses]:
        lines.append((what, GREY, False))
    return lines + [(s, ink if r.uses else GREY, False) for s in _use_lines(ws, r)]


def _short_note(ws: Worksheet, r: Row) -> list[tuple[str, str, bool]]:
    """The same in as few lines as it takes, for a page with too many numbers to say it all beside each:
    what the number is, is printed on its line, and in the table."""
    titles, done = {c.name: c for c in ws.calcs}, []
    for name, how in r.uses:
        if how != "check":
            c = titles[name]
            done.append(f"{how} {c.title}" + (f" {show(c.running[r.id], c.value.unit)}" if r.id in c.running and len(c.rows) > 1 else ""))
    if not done:
        done = ["in a check" if r.uses else "not used"]
    odd = "from the picture: OCR lost it" if r.typed else f"corrected from {r.printed}" if r.corrected else "OCR unsure: compare" if r.unsure else ""
    return [(f"{r.id}  {show_read(r.value, r.unit)}  " + "; ".join(done), AMBER if odd else "#222222" if r.uses else GREY, False)] \
        + ([(odd, AMBER, False)] if odd else [])


def _wrap(font, text: str, size: float, width: float) -> list[str]:
    out, cur = [], ""
    for w in text.split(" "):
        while font.text_length(w, size) > width and len(w) > 1:        # one word wider than the margin
            k = next(i for i in range(len(w), 0, -1) if i == 1 or font.text_length(w[:i], size) <= width)
            out += [cur] if cur else []
            out.append(w[:k])
            cur, w = "", w[k:]
        t = f"{cur} {w}" if cur else w
        if cur and font.text_length(t, size) > width:
            out.append(cur)
            t = w
        cur = t
    return out + [cur]


def _rgb(c: str):
    return tuple(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))


def places(ws: Worksheet) -> list[tuple[str, int, list]]:
    """Each page with anything on it: (doc, page, [(kind, thing, layer, span)]), in reading order."""
    at = {}

    def put(kind, x, doc, layer, span):
        for n in dict.fromkeys(g["page"] for g in ws.words(layer, span)):
            at.setdefault((doc, n), []).append((kind, x, layer, span))
            break
    for r in ws.ordered(ws.rows):
        if r.span:
            put("row", r, r.doc, r.layer, r.span)
    for g in ws.left_out:
        for x in g["numbers"]:
            if not any(r.layer.text == x["layer"].text and overlap(r.span, x["span"]) for r in ws.rows):
                put("left", x, x["doc"], x["layer"], x["span"])
    for c in ws.cover:
        for x in c["loose"]:
            put("loose", x, x["doc"], x["layer"], x["span"])
        for x in c["unsure"]:
            put("unsure", x, x["doc"], x["layer"], x["span"])
        for x in c["unread"]:
            put("unread", x, x["doc"], x["layer"], x["span"])
    docs = list(dict.fromkeys([r.doc for r in ws.rows] + [d for d, _ in at]))
    return [(d, n, at[d, n]) for d, n in sorted(at, key=lambda k: (docs.index(k[0]), k[1]))]


def overlay(ws: Worksheet, pics: Pictures) -> tuple[list[Sheet], int]:
    """The pages with their margins, and how many more there are than are drawn."""
    todo = [p for p in places(ws) if pics.has(p[0])]
    last_page = {}              # calc -> the last drawn page it takes a number from
    for i, (_, _, items) in enumerate(todo):
        for kind, x, _, _ in items:
            for name, how in (x.uses if kind == "row" else ()):
                if how != "check":
                    last_page[name] = i
    out = [_draw(ws, pics, p, i, last_page, i == len(todo) - 1) for i, p in enumerate(todo[:PAGES])]
    return out, len(todo) - len(out)


def _draw(ws, pics, place, index, last_page, final) -> Sheet:
    import pymupdf
    doc, n, items = place
    a = pics.page(doc, n)
    W, H = 612.0, 612.0 * a.shape[0] / a.shape[1]
    font, bold = pymupdf.Font("helv"), pymupdf.Font("hebo")
    fallback = pymupdf.Font("cjk")
    tint, inner = colors(ws), MARGIN - 34

    def box(layer, span):
        bs = [g["box"] for g in ws.words(layer, span) if g["page"] == n]
        return pymupdf.Rect(min(b[0] for b in bs) * W - 2, min(b[1] for b in bs) * H - 1.5,
                            max(b[2] for b in bs) * W + 2, max(b[3] for b in bs) * H + 1.5)

    def height(ls, size):
        return sum(len(_wrap(bold if h else font, t, size, inner)) for t, _, h in ls) * size * 1.25 + 5
    numbers = [x for kind, x, _, _ in items if kind == "row"]
    crowded = len(numbers) > 12 and sum(height(_notes(ws, x), NOTE_SIZE) for x in numbers) > H * .86
    size = NOTE_SIZE - 1.4 if crowded else NOTE_SIZE
    lead = size * 1.25

    notes = []                  # [y wanted, box or None, color, lines]
    boxes, links, says, lost = [], [], [], 0
    for kind, x, layer, span in items:
        b = box(layer, span)
        color = {"left": GREY, "loose": RED, "unsure": AMBER, "unread": AMBER}.get(kind) or (tint[x.category] if x.uses else GREY)
        boxes.append((kind, b, color))
        loc = _at({"doc": doc, "layer": layer, "span": span})
        if kind == "row":
            lines = _short_note(ws, x) if crowded else _notes(ws, x)
        elif kind == "loose":
            lines = [(f"{x['text'].strip()}: not accounted for", RED, True), ("neither used nor left out", RED, False)]
        elif kind == "unread":
            links.append((b, loc, "OCR read nothing here: is it an amount?"))
            lost += 1
            continue
        elif kind == "unsure":
            lines = [(f"OCR read “{x['text']}”, and wasn’t sure", AMBER, False), ("not on the worksheet: is it an amount?", AMBER, False)]
        else:
            links.append((b, loc, "left out: " + x["why"]))
            continue
        links.append((b, loc, "; ".join(t for t, _, _ in lines)))
        says.append("; ".join(t for t, _, _ in lines))
        wrapped = [(s, c, h) for t, c, h in lines for s in _wrap(bold if h else font, t, size, inner)]
        notes.append([(b.y0 + b.y1) / 2 - lead * .7, b, color, wrapped])
    notes.sort(key=lambda t: (round(t[0]), -t[1].x1))

    # at the foot: totals carried on, or reached; and on the last page, what is worked out from them
    foot = []
    here = {name for kind, x, _, _ in items if kind == "row" for name, how in x.uses if how != "check"}
    for c in ws.calcs:
        value = _shown(c)
        if c.name in here and last_page[c.name] == index:
            foot.append((f"{c.title} = {value}", True))
            if not c.running:
                foot.append((f"= {c.value.shown}", False))
        elif c.name in here and c.running:
            on = [x.id for kind, x, _, _ in items if kind == "row" and x.id in c.running]
            foot.append((f"{c.title}, carried forward: {show(c.running[ws.ordered([ws.by_id[i] for i in on])[-1].id], c.value.unit)}", False))
        elif final and c.name not in last_page:
            foot.append((f"{c.title} = {value}", True))
            foot.append((f"= {c.value.shown}", False))
    if final:
        foot += [(f"{'Holds' if c['ok'] else 'DOES NOT HOLD'}: {c['said']}", not c["ok"]) for c in ws.checks]
    if lost:
        foot.insert(0, (f"OCR read nothing from {lost} place{'s' * (lost != 1)} on this page (amber, dashed): look for amounts there", True))
    foot = [(s, h) for t, h in foot for s in _wrap(bold if h else font, t, size, inner)]
    says += [t for t, _ in foot]
    foot_h = len(foot) * lead + 12 if foot else 0

    # notes go beside their numbers, pushed apart where they'd overlap; a page with more than fit gets longer
    gap, y = 2.2 if crowded else 5, 8.0
    for t in notes:
        t.append(max(y, t[0]))
        y = t[4] + len(t[3]) * lead + gap
    limit = H - foot_h - 6
    if y > limit:
        edge = limit
        for t in reversed(notes):
            t[4] = min(t[4], edge - len(t[3]) * lead - gap)
            edge = t[4]
        if notes and notes[0][4] < 8:
            y = 8.0
            for t in notes:
                t[4] = max(y, t[4])
                y = t[4] + len(t[3]) * lead + gap
    bottom = max([t[4] + len(t[3]) * lead + gap for t in notes] or [0])
    full = max(H, bottom + foot_h + 6)

    d = pymupdf.open()
    pg = d.new_page(width=W + MARGIN, height=full)
    pg.draw_rect(pg.rect, color=None, fill=(1, 1, 1))
    pg.insert_image(pymupdf.Rect(0, 0, W, H), stream=_png(a))
    pg.draw_rect(pymupdf.Rect(W, 0, W + MARGIN, full), color=None, fill=(.972, .976, .984))
    pg.draw_line((W, 0), (W, full), color=(.8, .82, .86), width=.7)
    for kind, b, color in boxes:
        c = _rgb(color)
        if kind in ("left", "unsure", "unread"):
            pg.draw_rect(b, color=c, width=.6, dashes="[2 2] 0")
        else:
            pg.draw_rect(b, color=c, width=1.3, fill=c, fill_opacity=.13)
    x0 = W + 20

    def write(x, y, text, color, heavy):
        f = bold if heavy else font
        for ch_font, run in _runs(text, f, fallback):
            tw = pymupdf.TextWriter(pg.rect, color=_rgb(color))
            _, end = tw.append((x, y), run, font=ch_font, fontsize=size)
            draw = tw.write_text            # MuPDF's, not a file's
            draw(pg)
            x = end.x
    for want, b, color, lines, y in notes:
        c, mid = _rgb(color), y + lead * .62
        ym = b.y1               # along the foot of the line, not through what is printed beside it
        pg.draw_polyline([(b.x1, ym), (W + 2, ym), (x0 - 5, mid)], color=c, width=.7, stroke_opacity=.75)
        pg.draw_line((x0 - 5, y + 1), (x0 - 5, y + len(lines) * lead + 1), color=c, width=1.6)
        for i, (t, ink, heavy) in enumerate(lines):
            write(x0, y + lead * (i + .8), t, ink, heavy)
    if foot:
        top = full - foot_h
        pg.draw_rect(pymupdf.Rect(W + 8, top - 2, W + MARGIN - 6, full - 4), color=(.55, .6, .68), width=.7, fill=(1, 1, 1))
        for i, (t, heavy) in enumerate(foot):
            write(W + 14, top + lead * (i + .8) + 2, t, "#222222", heavy)
    png = pg.get_pixmap(dpi=DPI).tobytes("png")
    r = pg.rect
    return Sheet(doc, n, png, [([b.x0 / r.width, b.y0 / r.height, b.x1 / r.width, b.y1 / r.height], loc, t) for b, loc, t in links],
                 r.width, r.height, says)


def _runs(text: str, font, fallback):
    out = []
    for ch in text:
        f = font if font.has_glyph(ord(ch)) or not fallback.has_glyph(ord(ch)) else fallback
        if out and out[-1][0] is f:
            out[-1][1] += ch
        else:
            out.append([f, ch])
    return out


# -- in a page --------------------------------------------------------------------------------------------

def _shown(c: Calc) -> str:
    return c.shown()


def _full(c: Calc) -> str:
    """The value to more places, when what's shown is rounded."""
    return f" (to eight places, {c.shown(8).removeprefix('about ')})" if c.shown().startswith("about") else ""


class Viewed:
    """A worksheet as a page shows it: citations from the page, pictures into it."""

    def __init__(self, page, rid: str, ws: Worksheet, images: str):
        self.page, self.rid, self.ws, self.images = page, rid, ws, images
        self.pics = Pictures(page.m)
        self._cites = {}

    def cite(self, doc, layer=None, span=None, cells=None) -> str:
        """The document's citation, at the page a range is on."""
        from .literate import Part, Resolved
        at = None
        if layer is not None and span is not None and not cells:
            text = self.ws.text(layer)
            if isinstance(span, Spot):
                a, b = locators.page_range(text, span.page)
                span = (a, max(a + 1, b))
            at = locators.page_of(text, span[0]) if "\f" in text else 1
        if (doc, at) not in self._cites:
            r = Resolved("", "exact", doc=doc)
            if at:
                r = Resolved("", "exact", doc=doc, layer=layer, text=self.ws.text(layer), parts=[Part(*span)])
            self._cites[doc, at] = self.page.cite(r)
        return self._cites[doc, at] + (f" ({html.escape(cells)})" if cells else "")

    def row_cite(self, r: Row) -> str:
        sel = r.loc["select"]
        cells = f"{sel['sheet'] + ', ' if sel.get('sheet') else ''}{sel['cells']}" if "cells" in sel else None
        return self.cite(r.doc, r.layer, r.span, cells)

    def img(self, png: bytes, alt: str, cls="") -> str:
        import base64
        from .objects import sha256
        if self.images == "data":
            src = "data:image/png;base64," + base64.b64encode(png).decode()
        else:
            src = f"img/{sha256(png)[7:23]}.png"
            self.page.images[src] = png
        return f'<img src="{src}" alt="{html.escape(alt)}"' + (f' class="{cls}"' if cls else "") + ">"

    def sheet_cite(self, s: Sheet) -> str:
        layer = next((r.layer for r in self.ws.rows if r.doc == s.doc), None) or next(c["layer"] for c in self.ws.cover if c["doc"] == s.doc)
        a, b = locators.page_range(self.ws.text(layer), s.page)
        return self.cite(s.doc, layer, (a, max(a + 1, b)))

    def number_link(self, r: Row, text=None) -> str:
        return f'<a href="#ws-{self.rid}-{r.id}" title="{html.escape(show_read(r.value, r.unit))}">{html.escape(text or r.id)}</a>'


def value_html(v: Viewed, name: str) -> str | None:
    """``:calc{#id of=name}``: one result (or number), in a sentence."""
    c = next((c for c in v.ws.calcs if c.name == name), None)
    if c is None:
        return None
    return (f'<a class="adhoc-ws-value" href="#ws-{v.rid}-calc-{c.name}" title="{html.escape(f"{c.title}: {c.said}")}">'
            f'{html.escape(_shown(c))}</a>')


def ledger_html(v: Viewed) -> str:
    ws, e = v.ws, html.escape
    out = [f'<section class="adhoc-ws" data-ref="{e(v.rid)}">']
    # what came out, and how
    for c in ws.calcs:
        long = len(c.value.shown) > 240
        math = f'<p class="adhoc-ws-math">= {e(c.value.shown)}{e(_full(c))}</p>'
        nums = " ".join(v.number_link(r) for r in c.rows)
        given = [n for n in c.calcs if n in ws.given]
        out.append(
            f'<div class="adhoc-ws-calc" id="ws-{v.rid}-calc-{c.name}"><p class="adhoc-ws-result"><b>{e(c.title)}</b> '
            f'<b class="adhoc-ws-total">{e(_shown(c))}</b></p><p class="adhoc-ws-said">{e(c.said)}</p>'
            + (f'<details><summary>the arithmetic: {len(c.rows)} numbers</summary>{math}</details>' if long else math)
            + (f'<p class="adhoc-ws-from">from {nums}</p>' if nums else "")
            + "".join(f'<p class="adhoc-ws-typed">{e(show_read(ws.given[n]["amount"], ws.given[n]["unit"]))} is typed in, not from a '
                      f'document: {e(ws.given[n]["why"])}</p>' for n in given)
            + (f'<p class="adhoc-ws-bad">Counts {", ".join(c.twice)} more than once.</p>' if c.twice else "") + "</div>")
    # does it agree with what the documents say
    for c in ws.checks:
        l, r = show(c["left"].amount, c["left"].unit), show(c["right"].amount, c["right"].unit)
        mark = "✓ Checks" if c["ok"] else "✗ Does not check"
        diff = "" if c["ok"] else f" The difference is {show(c['difference'])}."
        out.append(f'<p class="adhoc-ws-check{"" if c["ok"] else " adhoc-ws-bad"}"><b>{mark}</b>: {e(c["said"])} '
                   f'({e(l)} and {e(r)}).{e(diff)}{" " + e(c["why"]) if c["why"] else ""} '
                   + " ".join(v.number_link(x) for x in c["rows"]) + "</p>")
    out += [_cover_html(v), _numbers_html(v), "</section>"]
    return "".join(out)


def _cover_html(v: Viewed) -> str:
    ws, e, out = v.ws, html.escape, []
    kind = lambda c: "numbers" if c["whole"] else "amounts"
    for c in ws.cover:
        t, left = c["tally"], [(k[1], n) for k, n in c["tally"].items() if isinstance(k, tuple)]
        parts = [f"{t['counted']} used"] + ([f"{t['checked']} only in a check"] if t["checked"] else []) \
            + ([f"{t['unused']} listed but not used"] if t["unused"] else []) + [f"{n} left out ({e(w)})" for w, n in left]
        a, b = c["pages"]
        where = "" if c["all"] else (f", page {a}" if a == b else f", pages {a}–{b}") + (", in part" if not _whole_pages(ws, c) else "")
        bad = len(c["loose"])
        out.append(f'<p class="adhoc-ws-cover{" adhoc-ws-bad" if bad else ""}"><b>{v.cite(c["doc"])}{where}</b>: {c["found"]} {kind(c)} found. '
                   + ", ".join(parts) + ". " + (f"<b>{bad} not accounted for:</b> " + ", ".join(
                       f'<a href="loc:{_at(x)}">{e(x["text"].strip())}</a>' for x in c["loose"]) + "." if bad else "None unaccounted for.") + "</p>")
    for doc in ws.uncovered:
        out.append(f'<p class="adhoc-ws-warn"><b>{v.cite(doc)}</b>: not looked through for amounts that aren’t on this worksheet.</p>')
    odd = [x for c in ws.cover for x in c["unsure"]]
    if odd:
        out.append('<p class="adhoc-ws-warn">OCR was unsure of these digits, and they don’t read as amounts. Compare them with the page: '
                   + ", ".join(f'<a href="loc:{_at(x)}" data-mode="page">{e(x["text"])}</a>' for x in odd) + "</p>")
    lost = {}
    for c in ws.cover:
        for x in c["unread"]:
            lost.setdefault((x["doc"], x["span"].page), []).append(x)
    for (doc, n), xs in lost.items():
        out.append(f'<p class="adhoc-ws-warn"><b>{v.cite(doc)}, page {n}</b>: there is print in {len(xs)} place{"s" * (len(xs) != 1)} that OCR read '
                   'nothing from, so an amount there is not on this worksheet or in these counts. Look at the page: '
                   + ", ".join(f'<a href="loc:{_at(x)}" data-mode="page">{i}</a>' for i, x in enumerate(xs[:20], 1)) + (" …" if len(xs) > 20 else "") + "</p>")
    if not ws.cover:
        out.append('<p class="adhoc-ws-cover adhoc-ws-bad">Nothing here says whether other amounts in the documents were missed.</p>')
    elif any(c["found"] for c in ws.cover):
        out.append('<p class="adhoc-ws-fine">Found by code, not by the agent: anything printed with cents, a thousands comma or a currency '
                   "sign" + (", and whole numbers that aren’t years or the numbers of forms and lines (under 100, only one right after its line’s number)" if any(c["whole"] for c in ws.cover) else "")
                   + ". An amount OCR garbled past recognizing isn’t found this way; a check against the document’s own totals catches that.</p>")
    if ws.left_out:
        out.append("<details><summary>The amounts left out</summary>" + "".join(
            f'<p>{e(g["why"])}: ' + ", ".join(f'<a href="loc:{_at(x)}">{e(x["text"].strip())}</a>' for x in g["numbers"]) + "</p>"
            for g in ws.left_out) + "</details>")
    return "<h3>What is and isn’t counted</h3>" + "".join(out)


def _whole_pages(ws, c) -> bool:
    text = ws.text(c["layer"])
    return tuple(locators.page_range(text, c["pages"])) == tuple(c["span"])


def _at(x) -> str:
    spot = isinstance(x["span"], Spot)
    return locators.format({"doc": x["doc"], **({} if spot else {"layer": x["layer"].id}), "select": select(x["span"])})


def _numbers_html(v: Viewed) -> str:
    ws, e, tint = v.ws, html.escape, colors(v.ws)
    fields = list(dict.fromkeys(k for r in ws.rows for k in r.fields))
    rows, head, pdf = [], None, v.page.sheets is not None
    for r in ws.ordered(ws.rows):
        cite = v.row_cite(r)
        if cite != head:
            rows.append(f"<h4>{cite}</h4>" if pdf else f'<tr class="adhoc-ws-doc"><td colspan="5"><b>{cite}</b></td></tr>')
            head = cite
        loc = ws.source(r)
        png = v.pics.strip(ws, r)
        mode = ' data-mode="page"' if r.conf is not None or r.typed else ""
        printed = "" if r.typed else f'<span data-text="{loc}">{e(r.printed)}</span>'
        if png:
            see = f'<a href="loc:{loc}"{mode}>{v.img(png, r.printed or show_read(r.value, r.unit), "adhoc-ws-strip")}</a>'
        else:
            a, b = r.line or r.span or (0, 0)
            line = locators.format({"doc": r.doc, "layer": r.layer.id, "select": {"char": [a, b]}})
            see = f'<a href="loc:{loc}"><span data-text="{line}">{e(ws.text(r.layer)[a:b])}</span></a>' if b else ""
        note = '<br><span class="adhoc-ws-warn">read from the picture by your agent: OCR has nothing here</span>' if r.typed else \
            f'<br><span class="adhoc-ws-warn">corrected by your agent: the text says “{printed}”</span>' if r.corrected else \
            '<br><span class="adhoc-ws-warn">OCR was unsure: compare with the picture</span>' if r.unsure else ""
        what = " · ".join([e(x) for x in (r.category, r.label) if x] + [f"{e(k)}: {e(r.fields[k])}" for k in fields if k in r.fields])
        uses = "<br>".join(e(s) for s in _use_lines(ws, r))
        if pdf:                     # MuPDF sets a table with pictures badly: a paragraph for each, and its picture
            if png:
                see = v.img(png, r.printed).replace("<img", '<img width="440"')
            rows.append(f'<p><b>{e(r.id)}: {e(show_read(r.value, r.unit))}</b> <span style="color: {tint[r.category]}">{what}</span> '
                        f'{uses.replace("<br>", "; ")}{note}<br>{see}</p>')
            continue
        rows.append(f'<tr id="ws-{v.rid}-{r.id}" data-ref="{e(v.rid)}"><td>{e(r.id)}</td><td class="adhoc-ws-n"><b>{e(show_read(r.value, r.unit))}</b>{note}</td>'
                    f'<td><span style="color: {tint[r.category]}">{what or "—"}</span></td><td>{uses}</td><td>{see}</td></tr>')
    fine = ('<p class="adhoc-ws-fine">Your agent chose the numbers and said what each is. The values were read from the documents, and the '
            "math was done, by code.</p>")
    if pdf:
        return "<h3>The numbers</h3>" + "".join(rows) + fine
    return ("<h3>The numbers</h3><table class=\"adhoc-ws-numbers\"><thead><tr><th></th><th>Read as</th><th>What it is</th>"
            "<th>What was done with it</th><th>In the document</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>" + fine)


def pages_html(v: Viewed) -> str:
    sheets, more = overlay(v.ws, v.pics)
    out = [f'<section class="adhoc-ws-pages" data-ref="{html.escape(v.rid)}">']
    if not sheets:
        out.append('<p class="adhoc-ws-fine">None of these documents has pages of its own to mark up.</p>')
    else:
        out.append('<p class="adhoc-ws-fine">A solid box is a number on the worksheet, a grey dashed one an amount left out, an amber one digits '
                   "OCR was unsure of, and a red one an amount not accounted for.</p>")
    for s in sheets:
        if v.page.sheets is not None:           # a PDF: each on a page of its own, at the end
            v.page.sheets.append(s)
            continue
        links = "".join(f'<a href="loc:{loc}" data-ref="{html.escape(v.rid)}" title="{html.escape(t)}" style="font-size: 0; position: absolute; left: {x0:.2%}; top: {y0:.2%}; '
                        f'width: {x1 - x0:.2%}; height: {y1 - y0:.2%}">{html.escape(t)}</a>' for (x0, y0, x1, y1), loc, t in s.links) \
            if getattr(v.page, "review", True) else ""
        out.append(f'<p class="adhoc-ws-where"><b>{v.sheet_cite(s)}</b></p>'
                   f'<div class="adhoc-ws-sheet" style="position: relative">{v.img(s.png, " | ".join(s.says))}{links}</div>')
    if v.page.sheets:
        out.append(f"<p>The marked pages ({len(sheets)}) are at the end of this file: " + "; ".join(v.sheet_cite(s) for s in sheets) + ".</p>")
    if more:
        out.append(f'<p class="adhoc-ws-bad">{more} more marked pages are not drawn; the table has their numbers.</p>')
    return "".join(out) + "</section>"


STYLE = """
.adhoc-ws-calc { border: 1px solid #d5d9e0; border-radius: 6px; padding: .5em .9em; margin: .7em 0; }
.adhoc-ws-calc p { margin: .15em 0; }
.adhoc-ws-result { font-size: 1.1em; }
.adhoc-ws-total { margin-left: .8em; font-variant-numeric: tabular-nums; }
.adhoc-ws-said, .adhoc-ws-from { color: #555; font-size: .88em; }
.adhoc-ws-math { font: 13px/1.5 ui-monospace, Menlo, Consolas, monospace; overflow-wrap: anywhere; }
.adhoc-ws-typed, .adhoc-ws-warn { color: #a86400; font-size: .85em; }
.adhoc-ws-check { color: #1b7f5a; }
.adhoc-ws-bad { color: #c62828; }
.adhoc-ws-fine { color: #666; font-size: .82em; }
.adhoc-ws details summary { cursor: pointer; font-size: .88em; color: #36a; }
.adhoc-ws-numbers { font-size: .86em; }
.adhoc-ws-numbers td { padding: .35em .5em; }
.adhoc-ws-numbers td:last-child { width: 48%; }
.adhoc-ws-doc td { background: #f3f5f8; }
.adhoc-ws-n { font-variant-numeric: tabular-nums; }
.adhoc-ws-strip { max-width: 100%; max-height: 3.2em; border: 1px solid #ddd; display: block; }
.adhoc-ws-value { color: inherit; font-weight: 600; text-decoration: underline dotted; }
.adhoc-ws-sheet { border: 1px solid #ccc; margin-bottom: 1em; }
.adhoc-ws-sheet img { width: 100%; display: block; }
"""


# -- Word -----------------------------------------------------------------------------------------------------

def write_docx(w, v: Viewed, pages: bool):
    """The same, with Word's own tables (``w``: pagedocx.Writer)."""
    import io
    import re
    from docx.shared import Inches, Pt, RGBColor
    ws, plain = v.ws, lambda s: html.unescape(re.sub(r"<[^>]+>", "", s))

    def para(text, bold=False, color=None, size=None):
        run = w.doc.add_paragraph().add_run(text)
        run.bold = bold or None
        if color:
            run.font.color.rgb = RGBColor.from_string(color[1:])
        if size:
            run.font.size = Pt(size)
    if pages:
        sheets, more = overlay(ws, v.pics)
        room = w.doc.add_section()              # as large as the paper allows: the margins' words are small
        room.left_margin = room.right_margin = room.top_margin = room.bottom_margin = Inches(.5)
        for i, s in enumerate(sheets):
            para(plain(v.sheet_cite(s)), bold=True)
            w.doc.paragraphs[-1].paragraph_format.page_break_before = i > 0
            w.doc.paragraphs[-1].paragraph_format.keep_with_next = True
            h = s.height * 7.5 / s.width
            w.doc.add_picture(io.BytesIO(s.png), width=Inches(7.5 * min(1, 9.2 / h)))
        if more:
            para(f"{more} more marked pages are not drawn; the table has their numbers.", color=RED)
        return
    for c in ws.calcs:
        para(f"{c.title}: {_shown(c)}", bold=True)
        para(c.said + f"\n= {c.value.shown}{_full(c)}" + (f"\nfrom {', '.join(r.id for r in c.rows)}" if c.rows else ""), size=9)
        for n in c.calcs:
            if n in ws.given:
                g = ws.given[n]
                para(f"{show_read(g['amount'], g['unit'])} is typed in, not from a document: {g['why']}", color=AMBER, size=9)
        if c.twice:
            para(f"Counts {', '.join(c.twice)} more than once.", color=RED)
    for c in ws.checks:
        para(f"{'Checks' if c['ok'] else 'Does not check'}: {c['said']} ({show(c['left'].amount, c['left'].unit)} and "
             f"{show(c['right'].amount, c['right'].unit)}). {c['why']}", color=None if c["ok"] else RED)
    w.doc.add_heading("What is and isn’t counted", level=3)
    for p in re.findall(r"<p[^>]*>(.*?)</p>", _cover_html(v), re.S):
        para(plain(p), size=9)
    w.doc.add_heading("The numbers", level=3)
    t = w.doc.add_table(rows=1, cols=4)
    t.style, t.autofit = "Table Grid", False
    for cell_, h in zip(t.rows[0].cells, ("", "Read as", "What it is, and what was done with it", "In the document")):
        cell_.paragraphs[0].add_run(h).bold = True
    for r in ws.ordered(ws.rows):
        cells = t.add_row().cells
        cells[0].text = r.id
        cells[1].text = show_read(r.value, r.unit) + ("\nread from the picture: OCR has nothing here" if r.typed else
                                                     f"\ncorrected: the text says “{r.printed}”" if r.corrected else
                                                     "\nOCR was unsure" if r.unsure else "")
        cells[2].text = "\n".join([" · ".join(x for x in (r.category, r.label, *r.fields.values()) if x), *_use_lines(ws, r)])
        cells[3].text = plain(v.row_cite(r))
        png = v.pics.strip(ws, r)
        if png:
            cells[3].add_paragraph().add_run().add_picture(io.BytesIO(png), width=Inches(2.35))
    for col, width in enumerate((.7, 1.05, 1.75, 2.5)):
        t.columns[col].width = Inches(width)
        for row in t.rows:
            row.cells[col].width = Inches(width)


# -- Excel -----------------------------------------------------------------------------------------------------

def write_xlsx(ws: Worksheet, out, names: dict | None = None) -> dict:
    """Numbers, calculations with live formulas over them, and what was left out. ``names``: doc -> citation."""
    import re
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    names = names or {}
    wb = Workbook()
    sums, nums = wb.active, wb.create_sheet("Numbers")
    sums.title = "Calculations"

    def put(sheet, row, values, bold=False):
        for i, x in enumerate(values, 1):
            c = sheet.cell(row, i)
            if isinstance(x, tuple):            # a formula of ours: anything else that starts with = is a document's words
                c.value = x[0]
            else:
                c.value = x
                if isinstance(x, str):
                    c.data_type = "s"
            if bold:
                c.font = Font(bold=True)
            c.alignment = Alignment(vertical="top", wrap_text=isinstance(x, str) and len(x) > 24)

    safe = lambda s: re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", s)
    fields = list(dict.fromkeys(k for r in ws.rows for k in r.fields))
    put(nums, 1, ["ID", "Value", "Printed", "Category", *fields, "Label", "Document", "Page", "Line in the document", "Note", "Locator"], True)
    at = {}
    for i, r in enumerate(ws.ordered(ws.rows), 2):
        at["row", r.id] = ("Numbers", i)
        note = "read from the picture by the agent: OCR has nothing here" if r.typed else f"corrected: the text says {r.printed}" if r.corrected else "OCR unsure: compare with the page" if r.unsure else ""
        line = ws.printed_line(r)
        put(nums, i, [r.id, float(r.value), safe(r.printed), r.category, *[r.fields.get(k, "") for k in fields], r.label,
                      names.get(r.doc, r.doc), r.page, safe(line), note, ws.source(r)])
        nums.cell(i, 2).number_format = "#,##0.00##"

    def ref(kind, name):
        sheet, row = at[kind, name]
        return f"{sheet}!$B${row}" if sheet != "Calculations" else f"$B${row}"

    def formula(x: str) -> str:
        """Our markers as cells, with runs of rows as ranges (Excel takes 255 arguments at most)."""
        def group(m):
            keys = re.findall("\x01row:(.*?)\x02", m.group())
            rows, runs = [at["row", k][1] for k in keys], []
            for n in rows:
                if runs and n == runs[-1][1] + 1:
                    runs[-1][1] = n
                else:
                    runs.append([n, n])
            return ",".join(f"Numbers!$B${a}" + (f":$B${b}" if b > a else "") for a, b in runs)
        x = re.sub("\x01row:[^\x02]*\x02(?:,\x01row:[^\x02]*\x02)+", group, x)
        return "=" + re.sub("\x01(\\w+):(.*?)\x02", lambda m: ref(m[1], m[2]), x)

    row = 1
    if ws.given:
        put(sums, row, ["Typed in", "Value", "Where it comes from"], True)
        for g in ws.given.values():
            row += 1
            at["given", g["name"]] = ("Calculations", row)
            put(sums, row, [g.get("title") or g["name"], float(g["amount"]), g["why"]])
            sums.cell(row, 1).fill = PatternFill("solid", fgColor="FFF2CC")
        row += 2
    put(sums, row, ["Calculation", "Result (live formula)", "In words", "Result (adhocdocs)", "Agree"], True)
    for c in ws.calcs:
        row += 1
        at["calc", c.name] = ("Calculations", row)
        f = formula(c.value.excel)
        if len(f) > 8000 or f.count(",") > 250:
            raise ValueError(f"{c.name} takes more separate numbers than an Excel formula can hold: split it into parts")
        put(sums, row, [c.title, (f,), c.said, float(c.value.amount), (f'=IF(ABS(B{row}-D{row})<0.000001,"yes","NO")',)])
        for col in (2, 4):
            sums.cell(row, col).number_format = "0.00##%" if c.percent else "#,##0.00##"
    if ws.checks:
        row += 2
        put(sums, row, ["Check", "Holds (live formula)", "Why", "Holds (adhocdocs)"], True)
        for c in ws.checks:
            row += 1
            a, b = formula(c["left"].excel), formula(c["right"].excel)
            op = _excel_op(c["formula"])
            put(sums, row, [c["said"], (f'=IF(ROUND(({a[1:]})-({b[1:]}),6){op}0,"yes","NO")',), c["why"], "yes" if c["ok"] else "NO"])
    if ws.cover or ws.left_out:
        rest = wb.create_sheet("Not counted")
        put(rest, 1, ["Amount", "Why", "Document", "Locator"], True)
        i = 1
        for why, x in [("NOT ACCOUNTED FOR", x) for c in ws.cover for x in c["loose"]] + [(g["why"], x) for g in ws.left_out for x in g["numbers"]]:
            i += 1
            put(rest, i, [safe(x["text"].strip()), why, names.get(x["doc"], x["doc"]), _at(x)])
        rest.freeze_panes = "A2"
        for col, width in zip("ABCD", (14, 40, 34, 40)):
            rest.column_dimensions[col].width = width
    nums.freeze_panes = "B2"
    for i, width in enumerate([7, 13, 13, 18, *[12] * len(fields), 20, 34, 6, 60, 30, 40], 1):
        nums.column_dimensions[get_column_letter(i)].width = width
    for col, width in zip("ABCDE", (40, 20, 60, 20, 8)):
        sums.column_dimensions[col].width = width
    wb.save(str(out))
    return {"written": str(out), "numbers": len(ws.rows), "calculations": len(ws.calcs)}


def _excel_op(formula: str) -> str:
    import ast
    from .worksheet import COMPARE
    return COMPARE[type(ast.parse(formula.strip(), mode="eval").body.ops[0])][1]
