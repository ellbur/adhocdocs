"""Worksheets: arithmetic on numbers in documents that a reader can check (docs/WORKSHEETS.md).

A worksheet is a JSON file (``worksheets/NAME.worksheet.json``) saying which
numbers, what each is, and what to do with them. The agent writes it with
**passages** for the numbers, never the numbers themselves; :func:`build`
finds each passage and writes the file back with locators and quote
fingerprints. No result is stored: :class:`Worksheet` reads the numbers from
the documents and does the math each time it is shown, in decimal arithmetic.

::

    {"title": "Bank fees, January to March",
     "currency": "$",                       for numbers printed without a sign (optional)
     "decimal": ",",                        for 1.234,56 (optional)
     "rows": [
       {"id": "n1",                         a name formulas can use (given if left out)
        "amount": PASSAGE,                  where the number is
        "category": "Fees",                 what the agent says it is
        "fields": {"month": "2026-01"},     other labels, to select by (text)
        "label": "wire fee",                the agent's words for it (optional)
        "read_as": "1,204.50"}],            when the text is misread: shown as a correction
     "given": [{"name": "months", "value": "3", "why": "January to March"}],
     "calcs": [
       {"name": "fees", "title": "Bank fees", "formula": "sum(category == 'Fees')"},
       {"name": "monthly", "formula": "fees / months"}],    ("percent": true shows a share as 12.5%)
     "checks": [{"formula": "opening + deposits - fees == closing", "why": "the bank's own balance"}],
     "cover": [{"in": DOC, "pages": [1, 3]}],
     "left_out": [{"why": "running balance", "numbers": [PASSAGE, …]}]}

A PASSAGE is a row as ``page ref add --batch`` takes it (``{"loc"}``,
``{"doc", "start", "end"}``, ``{"in", "words"}``), or ``{"in": DOC, "line":
"some words on its line", "n": 2}``, the second number on the one line with
those words. It must cover one number and nothing else. A number OCR lost has no text to
name: ``{"in": DOC, "page": 2, "xywh": [x, y, w, h]}`` (fractions of the page,
as ``worksheet find`` lists them) with a ``read_as``, which the reader sees was
read from the picture by the agent.

**Formulas** have ``+ - * /``, parentheses, names (rows, given values,
earlier calcs), and ``sum count avg min max round abs``. ``sum``, ``count``,
``avg``, ``min`` and ``max`` take names, ``all``, or a condition on the rows:
``category``, ``amount`` or a field, with ``== != < <= > >= in and or not``.
A formula can't hold a number other than 0, 1 and 100 (and ``round``'s
places): any other is a ``given``, with a reason, so every number on a
worksheet either comes from a document or is marked as typed in.

**cover** says which parts of the documents the worksheet accounts for. The
code looks there for everything that looks like an amount, and reports each
one that is neither a row nor left out with a reason. ``"whole": true`` counts
whole numbers without a comma too (tax forms in whole dollars), but not years
or the numbers of forms and lines; one under 100 only right after its line's. On a scan it also looks for
print OCR made nothing of: a lost amount leaves no text to find.
"""

import ast
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from pathlib import Path

from . import locators
from .matter import Matter

LOW_CONFIDENCE = 0.8            # an amount is one word, and a wrong digit in it matters: stricter than for prose
PRECISION = Context(prec=40, rounding=ROUND_HALF_UP)
FUNCS = ("sum", "count", "avg", "min", "max", "round", "abs")
WORDS = {"amount", "category", "all", *FUNCS}
KEYS = {"title", "currency", "decimal", "rows", "given", "calcs", "checks", "cover", "left_out", "note"}
ROW_KEYS = {"id", "amount", "category", "fields", "label", "read_as"}


class WorksheetError(ValueError):
    pass


class Unclear(WorksheetError):
    """Passages that weren't found, or aren't one number: ``problems`` has each."""
    def __init__(self, problems):
        super().__init__(f"{len(problems)} passage{'s' * (len(problems) != 1)} not found, or not one number: nothing was written")
        self.problems = problems


# -- numbers in text ---------------------------------------------------------------------------------

_CUR = r"(?:[$€£¥₹]|\bRs\.?(?=\s?\d))"
_DIGITS = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+"
_NUMBER = re.compile(rf"(?P<open>\()?\s*(?P<m1>[-−–])?\s*(?P<c>{_CUR})?\s*(?P<m2>[-−–])?\s*(?P<n>{_DIGITS})\.?\s*(?P<pct>%)?\s*(?P<close>\))?(?P<m3>[-−–])?\s*(?P<c2>[$€£¥₹])?")
_SWAP = str.maketrans(",.", ".,")
# an amount in running text: a currency sign, a thousands comma or two decimals, and not a piece of
# something else (a date, a part number, 5.3.4, 10×1.25)
_FIND = re.compile(rf"(?<![\w.,/×:#-])(?:\(\s?)?(?:[-−–]\s?)?(?:{_CUR}\s?)?[-−–]?(?:{_DIGITS})(?:\s?\))?-?(?![\w%/×:]|[.,-]\d|\s?%)(?:\s?[€₹](?!\s?\d))?")
_CENTS = re.compile(r"\.\d\d\D*$")
# what OCR makes of an amount: digits with letters or separators where digits should be
_GARBLED = re.compile(rf"(?<!\S)[(\-−–]?{_CUR}?[\dOoIlSBZ|]{{1,3}}(?:[.,][\dOoIlSBZ|]{{2,3}})+[)\-]?(?!\S)")
_SPLIT = re.compile(rf"(?<![\w.,/]){_CUR}?\s?\d{{1,3}}(?:,\d{{3}})*(?:(?:,\s+|\s+,\s*)\d{{3}}\.\d\d|(?:\.\s+|\s+\.)\d\d)(?![\w/]|[.,]\d)")


_REFERS = re.compile(r"(?:\b(?:forms?|lines?|sch(?:edule|\.)?|pub(?:lication|\.)?|section|sec\.|page|box|part|step|no\.)(?:\(s\))?[\s:]*|[-#])$", re.I)
_DATE = re.compile(r"[\dOoIl]{1,4}[/-][\dOoIl]{1,2}(?:[/-][\dOoIl]{2,4})?")


def parse(text: str, decimal: str = ".") -> tuple[Decimal, str | None] | None:
    """A printed number's value and currency sign, or None if the text isn't exactly one number.
    Parentheses and a minus on either side are negative; ``6.2%`` is 0.062."""
    t = " ".join(text.split())
    m = _NUMBER.fullmatch(t.translate(_SWAP) if decimal == "," else t)
    if not m or bool(m["open"]) != bool(m["close"]):
        return None
    minus = sum(bool(m[k]) for k in ("open", "m1", "m2", "m3"))
    if minus > 1:
        return None
    v = Decimal(m["n"].replace(",", ""))
    if m["pct"]:
        v = v.scaleb(-2)
    if m["c"] and m["c2"]:
        return None
    unit = m["c"] or m["c2"]
    return (-v if minus else v), "₹" if unit and unit.startswith("Rs") else unit


# 414 38- or 1,204 50, or 414 38 alone on its line: an amount whose point OCR lost
_LOST_POINT = re.compile(rf"(?<![\w.,/])((?:{_CUR} ?)?(?:\d{{1,3}}(?:,\d{{3}})+ \d\d|\d{{1,3}} \d\d-|(?<=\n)\d{{1,3}} \d\d(?=\n)))(?![\w/]|[.,]\d)")
_SPACED = re.compile(r"(?<![\w.,])\d{1,3}(?:[ \u00a0\u202f]\d{3})+\.\d\d(?!\d)")
_DOTTED = re.compile(r"\d\d?[.,]\d\d?[.,](?:\d\d){1,2}")           # 21.05.14, a date


def _whole(t: str, m, v: Decimal) -> bool:
    """Whether a whole number without a comma may be an amount: on a form most are line and form numbers."""
    return abs(v) >= 100 and not (v == v.to_integral_value() and 1900 <= abs(v) < 2100) and not _REFERS.search(t[max(0, m.start() - 24):m.start()])


def find(text: str, start: int = 0, end: int | None = None, decimal: str = ".", whole=False) -> list[dict]:
    """Everything in ``text[start:end]`` that looks like an amount: ``start``, ``end``, and ``value``
    (None for what looks like an amount OCR garbled, which needs a ``read_as``)."""
    end = len(text) if end is None else end
    t = text[start:end]
    if decimal == ",":
        t = t.translate(_SWAP)
    out = []
    for m in _FIND.finditer(t):
        s, skip = m.group(), 0
        if s[0] in "€₹" and s[-1] in "€₹" and len(s) > 1:       # 3.50 € 0.75 €: the first sign is the number before's
            skip = len(s) - len(s[1:].lstrip())
            s = s[skip:]
        v = parse(s)
        if v and ((whole and _whole(t, m, v[0])) or re.search(_CUR, s) or re.search(r"\d,\d", s) or _CENTS.search(s)):
            a, b = m.start() + skip, m.end()
            if re.match(r"\D*00", s) and re.search(r"\d\s$", t[max(0, a - 2):a]):       # 10 000: the end of a number
                continue
            if s.startswith("(") != s.endswith(")"):
                continue
            out.append({"start": start + a, "end": start + b, "value": v[0]})
    odd = [m.span() for m in _SPLIT.finditer(t) if "\n" not in m.group() and "\f" not in m.group()]
    odd += [m.span() for m in _GARBLED.finditer(t)
            if parse(m.group()) is None and not _DOTTED.fullmatch(m.group()) and sum(c.isdigit() for c in m.group()) >= 2]
    if decimal == ",":              # 1 234,56: one number, or a quantity and a price
        odd += [m.span() for m in _SPACED.finditer(t)]
    odd += [m.span(1) for m in _LOST_POINT.finditer(t)]
    for a, b in odd:
        a, b = start + a, start + b
        if any(x["value"] is None and x["start"] < b and a < x["end"] for x in out):
            continue
        out = [x for x in out if not (x["start"] < b and a < x["end"])] + [{"start": a, "end": b, "value": None}]
    return sorted(out, key=lambda x: x["start"])


def show(v: Decimal, unit: str | None = None, places: int = 2) -> str:
    """1,234.50 with its sign and currency; more decimals than ``places`` are rounded (see ``exact``)."""
    v = v.normalize(PRECISION) + 0
    whole = v == v.to_integral_value() and unit is None
    q = v.quantize(Decimal(1).scaleb(-(0 if whole else places)), context=PRECISION)
    return ("−" if q < 0 else "") + (unit or "") + f"{abs(q):,f}"


def exact(v: Decimal, places: int = 2) -> bool:
    return v == v.quantize(Decimal(1).scaleb(-places), context=PRECISION)


def show_read(v: Decimal, unit: str | None = None) -> str:
    """A number as it was read from a document or typed as given: every decimal it has."""
    return show(v, unit, max(2, -v.normalize(PRECISION).as_tuple().exponent))


# -- text around a number ----------------------------------------------------------------------------

def line_of(text: str, start: int, end: int) -> tuple[int, int]:
    a = max(text.rfind("\n", 0, start), text.rfind("\f", 0, start)) + 1
    ends = [i for i in (text.find("\n", end), text.find("\f", end)) if i >= 0]
    return a, min(ends) if ends else len(text)


@dataclass(frozen=True)
class Spot:
    """A place on a page, for a number OCR made no text of (where others have a range of characters)."""
    page: int
    box: tuple          # x0, y0, x1, y1, as fractions of the page

    @property
    def select(self) -> dict:
        x0, y0, x1, y1 = self.box
        return {"page": self.page, "xywh": [round(v, 4) for v in (x0, y0, x1 - x0, y1 - y0)]}


def _spot(sel: dict) -> Spot:
    x, y, w, h = sel["xywh"]
    return Spot(sel["page"] if isinstance(sel["page"], int) else sel["page"][0], (x, y, x + w, y + h))


def overlap(a, b) -> bool:
    """Whether two places in one document (ranges of text, or spots on a page) share anything."""
    if not a or not b or isinstance(a, Spot) != isinstance(b, Spot):
        return False
    if isinstance(a, Spot):
        return a.page == b.page and a.box[0] < b.box[2] and b.box[0] < a.box[2] and a.box[1] < b.box[3] and b.box[1] < a.box[3]
    return a[0] < b[1] and b[0] < a[1]


def select(span) -> dict:
    return span.select if isinstance(span, Spot) else {"char": list(span)}


class Layout:
    """Where a layer's words are on its pages: what is printed beside a number, whatever order the text
    has it in (a statement's columns often come one after another)."""

    def __init__(self, geo: list[dict], text: str):
        self.text, self.pages, self.tilt = text, {}, {}
        for g in geo:
            self.pages.setdefault(g["page"], []).append(g)
        for n, gs in self.pages.items():
            self.tilt[n] = self._tilt(gs)

    def _tilt(self, gs) -> float:
        """How far a scanned page's lines drop across its width: the middle of what its long lines say."""
        out, first = [], gs[0]
        for g, after in zip(gs, gs[1:] + [None]):
            if after is None or "\n" in self.text[g["end"]:after["start"]]:
                a, b = first["box"], g["box"]
                if b[0] - a[2] > .25:
                    out.append(((b[1] + b[3]) - (a[1] + a[3])) / 2 / ((b[0] + b[2] - a[0] - a[2]) / 2))
                first = after
        return sorted(out)[len(out) // 2] if len(out) > 4 else 0.0

    def beside(self, words: list[dict]) -> tuple[list[dict], list[dict]]:
        """The words on the same printed line, and those right above, if they are words (a form's label, a
        column's heading) and not another number."""
        if not words:
            return [], []
        n = words[0]["page"]
        bs, k = [w["box"] for w in words if w["page"] == n], self.tilt.get(n, 0.0)
        x0, y0, x1, y1 = min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)
        tall, row, over = y1 - y0, [], []
        for g in self.pages.get(n, []):
            a, b, c, d = g["box"]
            drop = k * ((a + c) / 2 - (x0 + x1) / 2)
            mid = (b + d) / 2 - drop
            if y0 <= mid <= y1:
                row.append(g)
            elif b - drop < y0 and y0 - (d - drop) < 1.6 * tall and a < x1 + .02 and x0 - .1 < c:
                over.append((g, mid))
        row.sort(key=lambda g: g["box"][0])
        if over:
            low = max(y for _, y in over)
            over = sorted((g for g, y in over if low - y < .6 * tall), key=lambda g: g["box"][0])
            said = " ".join(self.text[g["start"]:g["end"]] for g in over)
            if sum(ch.isalpha() for ch in said) < 3 or sum(ch.isdigit() for ch in said) > sum(ch.isalpha() for ch in said) / 2:
                over = []
        return row, over

    def small(self, a: int, b: int, decimal=".") -> list[dict]:
        """Whole numbers under 100 in ``text[a:b]`` in a form's boxes: right after the line's number (``25b 92``).
        Anywhere else on a form they are nearly always the numbers of lines."""
        out = []
        for gs in self.pages.values():
            for g in gs:
                s = self.text[g["start"]:g["end"]]
                if a <= g["start"] and g["end"] <= b and re.fullmatch(r"\(?\d\d?\)?", s):
                    row = self.beside([g])[0]
                    i = next((i for i, w in enumerate(row) if w is g), 0)
                    before = self.text[row[i - 1]["start"]:row[i - 1]["end"]] if i else ""
                    v = parse(s, decimal)
                    if v and re.fullmatch(r"\d{1,2}[a-z]?", before) and before != s:
                        out.append({"start": g["start"], "end": g["end"], "value": v[0]})
        return out

    def find(self, a: int, b: int, decimal=".", whole=False) -> list[dict]:
        """:func:`find`, with what only the look of the page shows."""
        out = find(self.text, a, b, decimal, whole)
        if whole:
            out += [x for x in self.small(a, b, decimal) if not any(overlap((x["start"], x["end"]), (y["start"], y["end"])) for y in out)]
        return sorted(out, key=lambda x: x["start"])

    def say(self, words) -> str:
        return " ".join(self.text[g["start"]:g["end"]] for g in words)


def unread(page, boxes, tall=.009, dpi=110):
    """Where a page has what looks like a printed word and OCR has none: boxes, as fractions of the page.
    OCR can lose a whole column of a photographed page, or all of a page with two lines on it, and say
    nothing of it. ``tall``: how high words are, for a page with none."""
    import numpy as np
    import pymupdf
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width].astype(np.int32)
    h, w = a.shape
    k = 20
    s = np.pad(np.pad(a, k, mode="edge").cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    n = 2 * k
    mean = (s[n:n + h, n:n + w] - s[:h, n:n + w] - s[n:n + h, :w] + s[:h, :w]) / n ** 2
    ink = a < mean - 38
    tall = float(np.median([b[3] - b[1] for b in boxes]) if boxes else tall) * h
    for x0, y0, x1, y1 in boxes:
        ink[max(0, int(y0 * h) - 3):int(y1 * h) + 4, max(0, int(x0 * w) - 4):int(x1 * w) + 5] = False
    # runs of ink along each row, joined over the gaps between letters, then joined down the page
    gap, comps, above = max(2, int(tall * .45)), [], []
    for y in range(h):
        xs = np.flatnonzero(ink[y])
        now = []
        if len(xs):
            cut = np.flatnonzero(np.diff(xs) > gap)
            for i, j in zip(np.r_[0, cut + 1], np.r_[cut, len(xs) - 1]):
                x0, x1, c = int(xs[i]), int(xs[j]), None
                for p0, p1, pc in above:
                    if p0 <= x1 and x0 <= p1:
                        while "to" in pc:
                            pc = pc["to"]
                        if c is None:
                            c = pc
                        elif pc is not c:
                            c["b"] = [min(c["b"][0], pc["b"][0]), min(c["b"][1], pc["b"][1]), max(c["b"][2], pc["b"][2]), max(c["b"][3], pc["b"][3])]
                            c["ink"] += pc["ink"]
                            pc["to"] = c
                if c is None:
                    c = {"b": [x0, y, x1, y], "ink": 0}
                    comps.append(c)
                c["b"] = [min(c["b"][0], x0), c["b"][1], max(c["b"][2], x1), y]
                c["ink"] += int(j - i + 1)
                now.append((x0, x1, c))
        above = now
    bits = []
    for c in sorted((c for c in comps if "to" not in c), key=lambda c: c["b"][0]):
        x0, y0, x1, y1 = c["b"]
        if not (.5 * tall <= y1 - y0 + 1 <= 1.6 * tall and .12 <= c["ink"] / ((x1 - x0 + 1) * (y1 - y0 + 1)) <= .75):
            continue
        last = next((b for b in reversed(bits) if 0 <= x0 - b[2] <= .8 * tall and min(y1, b[3]) - max(y0, b[1]) > .6 * (y1 - y0)), None)
        if last:                    # pieces of one word
            last[1:] = [min(last[1], y0), x1, max(last[3], y1)]
        else:
            bits.append([x0, y0, x1, y1])
    return sorted(([x0 / w, y0 / h, (x1 + 1) / w, (y1 + 1) / h] for x0, y0, x1, y1 in bits
                   if 1.2 * (y1 - y0 + 1) <= x1 - x0 + 1 <= 25 * tall), key=lambda b: (b[1], b[0]))


def unread_spots(m: Matter, doc: str, geo: list[dict], first=1, last=None) -> list[Spot]:
    """:func:`unread` over a document's OCR'd pages, or some of them."""
    from .produce import pages_for
    if not any(g.get("conf") is not None for g in geo):
        return []
    pdf, on = pages_for(m, doc)[0], {}
    tall = sorted(g["box"][3] - g["box"][1] for g in geo)[len(geo) // 2]
    for g in geo:
        on.setdefault(g["page"], []).append(g["box"])
    return [Spot(n, tuple(b)) for n in range(max(1, first), min(len(pdf), last or len(pdf)) + 1)
            for b in unread(pdf[n - 1], on.get(n, []), tall)]


def _layer(m: Matter, doc: str, layer_id: str | None = None):
    content = m.state.documents.get(doc)
    if content is None:
        raise WorksheetError(f"no such document: {doc}")
    layer = m.state.layer(layer_id) if layer_id else m.state.primary_layer(content)
    if layer is None:
        raise WorksheetError(f"no text for {doc[:19]}")
    return layer


def _on_line(m: Matter, p: dict, decimal: str) -> dict:
    """``{"in", "line", "n"}``: the n-th number on the one line with those words."""
    from . import pages
    want, found = " ".join(str(p["line"]).lower().split()), []
    for doc in pages._docs_for(m, p.get("in")):
        try:
            layer = _layer(m, doc)
        except WorksheetError:
            continue
        text, pos = m.objects.get_text(layer.text), 0
        for ln in re.split(r"[\n\f]", text):
            if want in " ".join(ln.lower().split()):
                found.append((doc, layer, text, pos, pos + len(ln)))
            pos += len(ln) + 1
    if len({f[2][f[3]:f[4]] for f in found}) > 1 or len({f[3] for f in found}) > 1 or not found:
        seen = "; ".join(f[2][f[3]:f[4]].strip()[:80] for f in found[:6])
        raise WorksheetError(f"{p['line']!r} is on {len(found)} lines" + (f": {seen}" if seen else ""))
    doc, layer, text, a, b = found[0]
    nums = find(text, a, b, decimal) or find(text, a, b, decimal, whole=True)
    n = p.get("n") or (1 if len(nums) == 1 else None)
    if not n or not 1 <= n <= len(nums):
        raise WorksheetError(f"the line with {p['line']!r} has {len(nums)} numbers: say which with \"n\": "
                             + ", ".join(f"{i} is {text[x['start']:x['end']]}" for i, x in enumerate(nums, 1)))
    x = nums[n - 1]
    return locators.char_locator(doc, layer.id, text, x["start"], x["end"])


def _place(m: Matter, p, decimal: str) -> dict:
    """The durable locator of one passage; raises when it isn't clear which it is."""
    from . import pages
    if isinstance(p, dict) and "line" in p:
        return _on_line(m, p, decimal)
    if isinstance(p, dict) and "xywh" in p:
        docs = pages._docs_for(m, p.get("in") or p.get("doc"))
        if len({m.state.documents[d] for d in docs}) != 1:
            raise WorksheetError(f"{p.get('in')!r} names {len(docs)} documents")
        locs = [{"doc": docs[0], "select": {"page": p.get("page"), "xywh": p["xywh"]}}]
    elif isinstance(p, dict) and "doc" in p and "select" in p:
        locs = [p]
    else:
        row = {"loc": p} if isinstance(p, str) else dict(p)
        try:
            locs, res = pages.locate(m, row)
        except KeyError as e:
            raise WorksheetError(f"a passage needs {e} (or loc, line, words, or doc, start and end)")
        if not locs:
            raise WorksheetError("not clear which passage: " + json.dumps(res.get("candidates") or res, ensure_ascii=False)[:600])
    if len(locs) != 1:
        raise WorksheetError("a number is one passage")
    r = locators.resolve(m, locs[0])
    if r["status"] == "broken":
        raise WorksheetError(r.get("error") or "broken locator")
    loc = r["loc"]
    sel = loc.get("select") or {}
    if "xywh" in sel:
        return {"doc": loc["doc"], "select": {"page": sel["page"], "xywh": sel["xywh"]}}
    if "char" in sel:
        text = m.objects.get_text(m.state.layer(loc["layer"]).text)
        a, b = sel["char"]
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        return locators.char_locator(loc["doc"], loc["layer"], text, a, b)
    if "cells" in sel and "\t" not in r["text"] and "\n" not in r["text"]:
        return {k: loc[k] for k in ("doc", "layer", "select", "quote")}
    raise WorksheetError("a number is a range of text, or one spreadsheet cell")


def _cover(m: Matter, c: dict) -> dict:
    """What a ``cover`` entry names, as a range of a layer: ``{"loc", "whole"}``."""
    from . import pages
    keep = {"whole": True} if c.get("whole") else {}
    if "doc" in (c.get("loc") or {}) and "char" in (c["loc"].get("select") or {}):
        return {"loc": {k: c["loc"][k] for k in ("doc", "layer", "select")}, **keep}
    if "from" in c or "loc" in c or "start" in c:
        locs, _ = pages.locate(m, {k: v for k, v in c.items() if k != "whole"})
        if not locs:
            raise WorksheetError(f"cover: not clear which passage {json.dumps(c)} is")
        r = locators.resolve(m, locs[0])
        if r["status"] == "broken" or "text" not in r:
            raise WorksheetError(f"cover: {r.get('error') or 'names no text: say in, and pages'}")
        loc = r["loc"]
        if "char" not in loc["select"]:
            text = m.objects.get_text(m.state.layer(loc["layer"]).text)
            loc = {**loc, "select": {"char": list(locators.page_range(text, loc["select"]["page"]))}}
        return {"loc": {k: loc[k] for k in ("doc", "layer", "select")}, **keep}
    docs = pages._docs_for(m, c["in"])
    if len({m.state.documents[d] for d in docs}) != 1:
        raise WorksheetError(f"cover: {c['in']!r} names {len(docs)} documents")
    layer = _layer(m, docs[0])
    text = m.objects.get_text(layer.text)
    a, b = locators.page_range(text, c["pages"]) if c.get("pages") else (0, len(text))
    return {"loc": {"doc": docs[0], "layer": layer.id, "select": {"char": [a, b]}}, **keep}


def build(m: Matter, plan: dict) -> dict:
    """The plan with every passage found: what the worksheet file holds. A worksheet file is itself a
    plan, so an edited one can be built again. Raises :class:`Unclear`, with each problem."""
    if not isinstance(plan, dict) or not isinstance(plan.get("rows"), list) or not isinstance(plan.get("calcs"), list):
        raise WorksheetError("a worksheet is a JSON object with rows and calcs (worksheet --help)")
    if set(plan) - KEYS:
        raise WorksheetError(f"unknown: {', '.join(sorted(set(plan) - KEYS))}")
    decimal = plan.get("decimal") or "."
    if decimal not in (".", ","):
        raise WorksheetError('decimal is "." or ","')
    problems, rows, out = [], [], {k: plan[k] for k in ("title", "note", "currency", "decimal") if plan.get(k)}

    def place(p, **what):
        try:
            return _place(m, p, decimal)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            problems.append({**what, "passage": p, "error": str(e)})
        except Exception as e:                       # pages.PageError isn't a ValueError
            if type(e).__name__ != "PageError":
                raise
            problems.append({**what, "passage": p, "error": str(e)})

    taken = {r.get("id") for r in plan["rows"] if isinstance(r, dict)}
    fresh = (f"n{i}" for i in range(1, 10 ** 9) if f"n{i}" not in taken)
    for r in plan["rows"]:
        if not isinstance(r, dict) or "amount" not in r:
            raise WorksheetError(f"a row needs an amount: {json.dumps(r)[:120]}")
        if set(r) - ROW_KEYS:
            raise WorksheetError(f"row {r.get('id') or json.dumps(r)[:80]}: unknown {', '.join(sorted(set(r) - ROW_KEYS))} "
                                 "(other labels go in fields; the number itself is never typed)")
        rid = r.get("id") or next(fresh)
        loc = place(r["amount"], row=rid)
        if loc and "xywh" in loc["select"]:
            if not r.get("read_as"):
                problems.append({"row": rid, "error": "a place on a page has no text: look at it (view open), and give read_as"})
        elif loc and parse(loc["quote"]["exact"], decimal) is None and not r.get("read_as"):
            problems.append({"row": rid, "text": loc["quote"]["exact"],
                             "error": "isn't exactly one number: name only the number, or, if the text is misread, look at "
                                      "the page and give read_as"})
        rows.append({"id": rid, "amount": loc, **{k: r[k] for k in ("category", "fields", "label", "read_as") if r.get(k)}})
    out["rows"] = rows
    for k in ("given", "calcs", "checks"):
        if plan.get(k) or k == "calcs":
            out[k] = plan[k]
    cover = []
    for c in plan.get("cover") or []:
        try:
            cover.append(_cover(m, c))
        except Exception as e:
            if not isinstance(e, (ValueError, KeyError)) and type(e).__name__ != "PageError":
                raise
            problems.append({"cover": c, "error": str(e)})
    if cover:
        out["cover"] = cover
    left = []
    for g in plan.get("left_out") or []:
        if not g.get("why") or not isinstance(g.get("numbers"), list):
            raise WorksheetError('left_out is {"why": "…", "numbers": [passages]}')
        left.append({"why": g["why"], "numbers": [place(p, left_out=g["why"]) for p in g["numbers"]]})
    if left:
        out["left_out"] = left
    if problems:
        raise Unclear(problems)
    ws = Worksheet(m, out)
    if ws.errors:
        raise WorksheetError("; ".join(ws.errors))
    return out


def load(path) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise WorksheetError(f"{path}: {e}")
    if not isinstance(d, dict) or "rows" not in d or "calcs" not in d:
        raise WorksheetError(f"{path} isn't a worksheet")
    return d


def save(path, data: dict):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


# -- the worksheet, read and worked out ---------------------------------------------------------------

@dataclass
class Row:
    """One number: where it is, what the text there says, and how it was read."""
    id: str
    doc: str
    layer: object
    loc: dict
    printed: str
    value: Decimal | None
    unit: str | None
    category: str = ""
    fields: dict = field(default_factory=dict)
    label: str = ""
    corrected: bool = False         # read_as differs from what the text says
    span: tuple | Spot | None = None       # its characters in the layer, or its place on a page without text
    line: tuple | None = None       # … and its line's
    page: int | None = None
    conf: float | None = None       # OCR's confidence in its least certain word
    status: str = "exact"
    uses: list = field(default_factory=list)        # (calc name, how: "+", "−", "avg", …)

    @property
    def typed(self) -> bool:
        """Read from the picture by the agent: OCR has no text there."""
        return isinstance(self.span, Spot)

    @property
    def unsure(self) -> bool:
        return self.conf is not None and self.conf < LOW_CONFIDENCE


@dataclass
class Value:
    amount: Decimal
    unit: str | None = None
    counts: Counter | None = None   # for a sum: how often each row is in it, signed; None once it's more than a sum
    shown: str = ""                 # the arithmetic, with numbers for names
    excel: str = ""                 # the same as an Excel formula (cells by a marker the export fills in)
    atom: bool = True               # needs no parentheses


@dataclass
class Calc:
    name: str
    title: str
    formula: str
    said: str = ""                  # the formula in words
    value: Value | None = None
    rows: list = field(default_factory=list)        # the rows it takes directly, in document order
    calcs: list = field(default_factory=list)       # … and the names
    running: dict = field(default_factory=dict)     # row id -> total so far, for a plain sum
    twice: list = field(default_factory=list)       # rows it counts more than once, one way or another
    percent: bool = False           # a share, shown as 12.5%

    def shown(self, places=2) -> str:
        v = self.value.amount.scaleb(2, PRECISION) if self.percent else self.value.amount
        return ("" if exact(v, places) else "about ") + show(v, self.value.unit, places) + ("%" if self.percent else "")


def cell(kind: str, name: str) -> str:
    return f"\x01{kind}:{name}\x02"


class Worksheet:
    """``errors`` stop it (nothing it says can be relied on); ``issues`` are for the reader to see."""

    def __init__(self, m: Matter, data: dict):
        self.m, self.data = m, data
        self.title = data.get("title") or "Worksheet"
        self.decimal = data.get("decimal") or "."
        self.errors, self.issues, self.moved = [], [], []
        self.rows: list[Row] = []
        self.given: dict[str, dict] = {}
        self.calcs: list[Calc] = []
        self.checks: list[dict] = []
        self.cover: list[dict] = []
        self.left_out: list[dict] = []
        self.uncovered, self.corrected, self.to_check = [], [], []
        self._geo, self._texts, self._layouts = {}, {}, {}
        for r in data["rows"]:
            row = self._row(r)
            if row:
                self.rows.append(row)
        self.by_id = {r.id: r for r in self.rows}
        self._names()
        if not self.errors:
            self._same_number_twice()
        if not self.errors:
            with localcontext(PRECISION):
                self._work()
        if not self.errors:
            self._account()

    # reading

    def text(self, layer) -> str:
        if layer.id not in self._texts:
            self._texts[layer.id] = self.m.objects.get_text(layer.text)
        return self._texts[layer.id]

    def geometry(self, layer) -> list[dict]:
        if layer.id not in self._geo:
            from .produce import geometry
            self._geo[layer.id] = geometry(self.m, layer.id)
        return self._geo[layer.id]

    def layout(self, layer) -> Layout:
        if layer.id not in self._layouts:
            self._layouts[layer.id] = Layout(self.geometry(layer), self.text(layer))
        return self._layouts[layer.id]

    def printed_line(self, r: Row) -> str:
        """What is printed on a number's line, and the label above it if there is one: for a reader of text."""
        if r.span:
            row, over = self.layout(r.layer).beside(self.words(r.layer, r.span))
            if row or over:
                lay = self.layout(r.layer)
                return (f"[{lay.say(over)}] " if over else "") + lay.say(row)
        return self.text(r.layer)[r.line[0]:r.line[1]] if r.line else ""

    def words(self, layer, span) -> list[dict]:
        """The word boxes a range of text covers; a spot is its own."""
        if isinstance(span, Spot):
            return [{"page": span.page, "box": list(span.box)}]
        return [g for g in self.geometry(layer) if g["start"] < span[1] and span[0] < g["end"]]

    def _read(self, loc: dict, what: str):
        try:
            r = locators.resolve(self.m, loc)
        except (ValueError, KeyError) as e:
            r = {"status": "broken", "error": str(e)}
        if r["status"] == "broken" or not ("xywh" in (loc.get("select") or {}) or (loc.get("quote") or {}).get("exact")):
            self.errors.append(f"{what}: {r.get('error') or 'no quote fingerprint'} (build it again)")
            return None
        if r["status"] != "exact":
            self.moved.append(what)
        return r

    def _row(self, d: dict) -> Row | None:
        rid = str(d.get("id"))
        r = self._read(d["amount"], rid) if isinstance(d.get("amount"), dict) else None
        if r is None:
            if not isinstance(d.get("amount"), dict):
                self.errors.append(f"{rid}: no locator (build it)")
            return None
        loc, sel = r["loc"], r["loc"]["select"]
        spot = _spot(sel) if "xywh" in sel else None
        layer = _layer(self.m, loc["doc"]) if spot else self.m.state.layer(loc["layer"])
        read = None if spot else parse(r["text"], self.decimal)
        fix = parse(str(d["read_as"]), self.decimal) if d.get("read_as") else None
        if d.get("read_as") and fix is None:
            self.errors.append(f"{rid}: read_as {d['read_as']!r} isn't a number")
            return None
        use = fix or read
        if use is None:
            self.errors.append(f"{rid}: {r.get('text', 'a place on a page')!r} isn't exactly one number")
            return None
        row = Row(rid, loc["doc"], layer, loc, r.get("text", "").strip(), use[0], use[1] or (read and read[1]) or self.data.get("currency"),
                  str(d.get("category") or ""), {str(k): str(v) for k, v in (d.get("fields") or {}).items()},
                  str(d.get("label") or ""), corrected=bool(fix) and (read is None or fix[0] != read[0]), status=r["status"])
        if spot:
            row.span, row.page = spot, spot.page
            return row
        row.span = tuple(sel["char"]) if "char" in sel else tuple(r["span"]) if r.get("span") else None
        if row.span:
            text = self.text(layer)
            row.line = line_of(text, *row.span)
            words = self.words(layer, row.span)
            if words:
                row.page = words[0]["page"]
                confs = [g["conf"] for g in words if g.get("conf") is not None]
                row.conf = min(confs) if confs else None
        return row

    def _names(self):
        seen = set()
        fields = {k for r in self.rows for k in r.fields}
        for g in self.data.get("given") or []:
            v = parse(str(g.get("value", "")), self.decimal)
            if v is None or not g.get("why"):
                self.errors.append(f"given {g.get('name')}: needs a number (value) and where it comes from (why)")
                continue
            self.given[g["name"]] = {**g, "amount": v[0], "unit": v[1]}
        names = [r.id for r in self.rows] + list(self.given) + [c.get("name") for c in self.data["calcs"]]
        for f in fields:
            if f in WORDS or not f.isidentifier():
                self.errors.append(f"field {f!r}: use a plain word that isn't amount, category, all or a function")
        for n in names:
            if not isinstance(n, str) or not n.isidentifier() or n in WORDS or n in fields:
                self.errors.append(f"name {n!r}: use letters, digits and _, not a field or a function")
            elif n in seen:
                self.errors.append(f"two things are named {n!r}")
            seen.add(n)

    def _same_number_twice(self):
        seen = {}
        for r in self.rows:
            key = (self.m.state.documents[r.doc], r.layer.text)
            for other in seen.get(key, []):
                same = r.loc["select"] == other.loc["select"] or overlap(r.span, other.span)
                if same:
                    self.errors.append(f"{other.id} and {r.id} are the same number in the same document"
                                       + ("" if r.doc == other.doc else " (two copies of it)"))
            seen.setdefault(key, []).append(r)

    # working out

    def ordered(self, rows) -> list[Row]:
        """Rows as a reader meets them: documents in the order first listed, then down the page."""
        docs = list(dict.fromkeys(r.doc for r in self.rows))
        return sorted(rows, key=lambda r: (docs.index(r.doc), self._at(r), self.rows.index(r)))

    def _at(self, r: Row) -> tuple:
        if not r.typed:
            return r.span or (0, 0)
        y = (r.span.box[1] + r.span.box[3]) / 2             # after the last word printed above it or on its line
        before = [g["end"] for g in self.geometry(r.layer) if (g["page"], g["box"][1]) < (r.span.page, y)]
        return (max(before, default=0), int(y * 1e4))

    def _work(self):
        self.scope = {r.id: ("row", r) for r in self.rows} | {n: ("given", g) for n, g in self.given.items()}
        for c in self.data["calcs"]:
            calc = Calc(c["name"], c.get("title") or c["name"].replace("_", " ").capitalize(), str(c.get("formula") or ""), percent=bool(c.get("percent")))
            try:
                e = Evaluator(self, calc)
                calc.value = e.top(calc.formula)
                if calc.percent and calc.value.unit:
                    raise WorksheetError("percent is for a share, and this is an amount of money")
            except (WorksheetError, SyntaxError, ArithmeticError) as err:
                self.errors.append(f"{calc.name}: {_why(err)}")
                return
            calc.said = e.said
            self._finish(calc, e)
            self.calcs.append(calc)
            self.scope[calc.name] = ("calc", calc)
        for c in self.data.get("checks") or []:
            f = str(c.get("formula") or "")
            calc = Calc("", c.get("why") or f, f)
            try:
                e = Evaluator(self, calc)
                left, right, ok = e.compare(f)
            except (WorksheetError, SyntaxError, ArithmeticError) as err:
                self.errors.append(f"check {f!r}: {_why(err)}")
                return
            self._finish(calc, e, in_check=True)
            self.checks.append({"formula": f, "why": c.get("why") or "", "said": e.said, "left": left, "right": right,
                                "ok": ok, "rows": calc.rows, "difference": left.amount - right.amount})
            if not ok:
                self.issues.append({"check": f, "error": f"doesn't hold: {show(left.amount, left.unit)} against "
                                    f"{show(right.amount, right.unit)}, a difference of {show(left.amount - right.amount)}"})

    def _finish(self, calc: Calc, e: "Evaluator", in_check=False):
        calc.rows = self.ordered([self.by_id[i] for i in e.uses])
        calc.calcs = e.names
        for r in calc.rows:
            r.uses.append((calc.name, "check" if in_check else e.uses[r.id]))
        if in_check:
            return
        v = calc.value
        if v.counts is not None:
            calc.twice = sorted(i for i, n in v.counts.items() if abs(n) > 1)
            if calc.twice:
                self.issues.append({"calc": calc.name, "error": f"counts {', '.join(calc.twice)} more than once"})
            if e.plain and calc.rows:
                total = Decimal(0)
                for r in calc.rows:
                    total += r.value * v.counts[r.id]
                    calc.running[r.id] = total
        for what in e.empty:
            self.issues.append({"calc": calc.name, "error": f"no numbers match {what}"})

    # accounting for every amount

    def _account(self):
        """Every amount in what the worksheet covers: a row, left out (with why), or neither."""
        placed = []         # (content, layer text, span, what)
        for r in self.rows:
            if r.span:
                placed.append((r.layer.text, r.span, "row", r))
        for g in self.data.get("left_out") or []:
            spans = []
            for loc in g["numbers"]:
                r = self._read(loc, f"left out ({g['why']})")
                if r is None:
                    return
                sel = r["loc"]["select"]
                layer = _layer(self.m, r["loc"]["doc"]) if "xywh" in sel else self.m.state.layer(r["loc"]["layer"])
                span = _spot(sel) if "xywh" in sel else tuple(r["loc"]["select"]["char"]) if "char" in r["loc"]["select"] else tuple(r["span"] or (0, 0))
                spans.append({"doc": r["loc"]["doc"], "layer": layer, "span": span, "text": r.get("text") or f"(page {span.page}, not text)", "why": g["why"]})
                placed.append((layer.text, span, "left", g["why"]))
            self.left_out.append({"why": g["why"], "numbers": spans})
        for g in self.left_out:
            for x in g["numbers"]:
                hit = next((r for r in self.rows if r.layer.text == x["layer"].text and overlap(r.span, x["span"])), None)
                if hit and any(how != "check" for _, how in hit.uses):
                    self.errors.append(f"{hit.id} is used in a calculation and also left out ({g['why']})")
        for c in self.data.get("cover") or []:
            loc = c["loc"]
            layer = self.m.state.layer(loc["layer"])
            if layer is None or loc["doc"] not in self.m.state.documents or loc["doc"] in self.m.state.withdrawn:
                self.errors.append(f"cover: {loc['doc'][:19]} or its text is gone (build it again)")
                continue
            text = self.text(layer)
            a, b = loc["select"]["char"]
            found = self.layout(layer).find(a, b, self.decimal, c.get("whole", False))
            tally, loose = Counter(), []
            for x in found:
                hit = next((p for p in placed if p[0] == layer.text and overlap(p[1], (x["start"], x["end"]))), None)
                if hit is None:
                    ln = line_of(text, x["start"], x["end"])
                    loose.append({"doc": loc["doc"], "layer": layer, "span": (x["start"], x["end"]), "value": x["value"],
                                  "text": text[x["start"]:x["end"]], "line": ln})
                elif hit[2] == "left":
                    tally[("left", hit[3])] += 1
                elif any(how != "check" for _, how in hit[3].uses):
                    tally["counted"] += 1
                elif hit[3].uses:
                    tally["checked"] += 1
                else:
                    tally["unused"] += 1
            # digits OCR was unsure of that don't look like an amount: they may be what's left of one
            unsure = []
            for g in self.geometry(layer):
                w = text[g["start"]:g["end"]]
                if a <= g["start"] and g["end"] <= b and g.get("conf") is not None and g["conf"] < LOW_CONFIDENCE \
                        and sum(ch.isdigit() for ch in w) >= max(3, sum(ch.isalpha() for ch in w)) \
                        and not _DATE.fullmatch(w) and not re.fullmatch(r"(?:19|20)\d\d\W?|\W?\d\d-\d{3,7}", w) \
                        and not any(x["start"] < g["end"] and g["start"] < x["end"] for x in found) \
                        and not any(p[0] == layer.text and overlap(p[1], (g["start"], g["end"])) for p in placed):
                    unsure.append({"doc": loc["doc"], "layer": layer, "span": (g["start"], g["end"]), "text": w})
            pages = [locators.page_of(text, a), locators.page_of(text, max(a, b - 1))] if "\f" in text else [1, 1]
            unread = [{"doc": loc["doc"], "layer": layer, "span": s, "text": f"page {s.page}"}
                      for s in unread_spots(self.m, loc["doc"], self.geometry(layer), pages[0], None if b >= len(text) else pages[1])
                      if not any(p[0] == layer.text and overlap(p[1], s) for p in placed)] if _whole_range(text, a, b) else []
            self.cover.append({"doc": loc["doc"], "layer": layer, "span": (a, b), "pages": pages, "whole": bool(c.get("whole")),
                               "all": a == 0 and b == len(text), "found": len(found), "tally": tally, "loose": loose, "unsure": unsure, "unread": unread})
            if loose:
                self.issues.append({"cover": loc["doc"][:19], "error": f"{len(loose)} amount{'s' * (len(loose) != 1)} neither used nor "
                                    "left out: " + ", ".join(text[x["span"][0]:x["span"][1]] for x in loose[:8])
                                    + (" …" if len(loose) > 8 else "")})
            if unread:
                on = Counter(x["span"].page for x in unread)
                self.issues.append({"cover": loc["doc"][:19], "error": f"print that OCR read nothing from, in {len(unread)} place{'s' * (len(unread) != 1)} ("
                                    + ", ".join(f"page {n}: {k}" for n, k in on.items()) + "): look at the page; worksheet find lists them"})
        covered = {(c["doc"]) for c in self.cover}
        self.uncovered = [d for d in dict.fromkeys(r.doc for r in self.rows) if self.cover and d not in covered]
        fixed = [r.id for r in self.rows if r.corrected]
        self.to_check = [r.id for r in self.rows if r.unsure and not r.corrected]
        self.corrected = fixed

    # reporting

    def source(self, r: Row) -> str:
        return locators.format({k: r.loc[k] for k in ("doc", "layer", "select") if k in r.loc})

    def summary(self) -> dict:
        """For the agent: what it came to, and what needs attention."""
        if self.errors:
            return {"errors": self.errors}
        return {"results": {c.name: c.shown() for c in self.calcs}, "numbers": len(self.rows),
                **({"checks": f"{sum(c['ok'] for c in self.checks)} of {len(self.checks)} hold"} if self.checks else {}),
                **({"covered": f"{sum(c['found'] for c in self.cover)} amounts found, "
                               f"{sum(len(c['loose']) for c in self.cover)} unaccounted for"} if self.cover else
                   {"covered": "nothing: without cover, the reader can't tell whether an amount was missed"}),
                **({"not_covered": [d[:19] for d in self.uncovered]} if self.uncovered else {}),
                **({"read_as": self.corrected} if self.corrected else {}),
                **({"ocr_unsure_digits": [x["text"] for c in self.cover for x in c["unsure"]]} if any(c["unsure"] for c in self.cover) else {}),
                **({"ocr_unsure": self.to_check} if self.to_check else {}), "issues": self.issues}

    def record(self) -> dict:
        """Everything, for an export's provenance file."""
        num = lambda v: {"exact": format(v.amount, "f"), "shown": show(v.amount, v.unit)}
        return {"title": self.title,
                "numbers": [{"id": r.id, "locator": r.loc, "printed": r.printed, "value": format(r.value, "f"),
                             **({"read_as": True} if r.corrected else {}), **({"from_picture": True} if r.typed else {}), **({"ocr_confidence": r.conf} if r.conf is not None else {}),
                             "category": r.category, "fields": r.fields, "used_in": [n or "a check" for n, _ in r.uses]} for r in self.rows],
                "given": [{k: g[k] for k in ("name", "value", "why")} for g in self.given.values()],
                "calculations": [{"name": c.name, "title": c.title, "formula": c.formula, "arithmetic": c.value.shown,
                                  "exact": format(c.value.amount, "f"), "shown": c.shown(), "numbers": [r.id for r in c.rows]} for c in self.calcs],
                "checks": [{"formula": c["formula"], "why": c["why"], "holds": c["ok"], "left": num(c["left"]), "right": num(c["right"])}
                           for c in self.checks],
                "covered": [{"doc": c["doc"], "layer": c["layer"].id, "char": list(c["span"]), "amounts": c["found"],
                             **({"unread_print": [x["span"].select for x in c["unread"]]} if c["unread"] else {}),
                             "unaccounted": [{"char": list(x["span"]), "text": x["text"]} for x in c["loose"]],
                             "ocr_unsure": [{"char": list(x["span"]), "text": x["text"]} for x in c["unsure"]]} for c in self.cover],
                "left_out": [{"why": g["why"], "numbers": [{"doc": x["doc"], **select(x["span"]), "text": x["text"]} for x in g["numbers"]]}
                             for g in self.left_out],
                "issues": self.issues}


def _whole_range(text: str, a: int, b: int) -> bool:
    """Whether a range is whole pages (the looks of a page can't be matched to part of its text)."""
    return (a == 0 or text[a - 1] == "\f") and (b >= len(text) or text[b] == "\f" or text[b - 1] == "\f")


def _why(e: Exception) -> str:
    if isinstance(e, SyntaxError):
        return f"can't read the formula ({e.msg})"
    return "divides by zero" if isinstance(e, ZeroDivisionError) else str(e) or type(e).__name__


OPS = {ast.Add: ("+", "+"), ast.Sub: ("−", "-"), ast.Mult: ("×", "*"), ast.Div: ("÷", "/")}
COMPARE = {ast.Eq: ("is", "="), ast.NotEq: ("is not", "<>"), ast.Lt: ("is under", "<"), ast.LtE: ("is at most", "<="),
           ast.Gt: ("is over", ">"), ast.GtE: ("is at least", ">=")}
SAID = {"sum": "the sum of", "count": "how many", "avg": "the average of", "min": "the smallest of", "max": "the largest of"}


class Evaluator:
    """One formula, worked out. Python reads the syntax; nothing is run as Python: only the kinds of
    node below are known, and anything else is an error."""

    def __init__(self, ws: Worksheet, calc: Calc):
        self.ws, self.calc = ws, calc
        self.uses: dict[str, str] = {}
        self.names, self.empty = [], []
        self.plain = True           # only rows added and subtracted: a running total means something
        self.said = ""

    def top(self, formula: str) -> Value:
        node = ast.parse(formula.strip(), mode="eval").body
        v = self.value(node, 1)
        self.said = self.say(node)
        return v

    def compare(self, formula: str):
        node = ast.parse(formula.strip(), mode="eval").body
        if not isinstance(node, ast.Compare) or len(node.ops) != 1 or type(node.ops[0]) not in COMPARE:
            raise WorksheetError("a check compares two things: a == b")
        left, right = self.value(node.left, 1), self.value(node.comparators[0], 1)
        self.said = f"{self.say(node.left)} {'=' if isinstance(node.ops[0], ast.Eq) else COMPARE[type(node.ops[0])][0]} {self.say(node.comparators[0])}"
        return left, right, _compare(node.ops[0], left.amount, right.amount)

    # values

    def use(self, row: Row, how):
        old = self.uses.get(row.id)
        self.uses[row.id] = how if old in (None, how) else f"{old} {how}"

    def value(self, n, sign) -> Value:
        """``sign``: 1 or -1 while what's here is simply added or taken away, None inside anything else."""
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            add = isinstance(n.op, (ast.Add, ast.Sub))
            minus = isinstance(n.op, ast.Sub)
            if not add:
                self.plain, sign = False, None
            a = self.value(n.left, sign)
            b = self.value(n.right, -sign if minus and sign else sign)
            return self.combine(n.op, a, b)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            v = self.value(n.operand, -sign if sign else None)
            return Value(-v.amount, v.unit, v.counts and Counter({k: -c for k, c in v.counts.items()}), "−" + _wrap(v, "shown"),
                         "-" + _wrap(v, "excel"), False)
        if isinstance(n, ast.Constant) and type(n.value) is int:
            if n.value not in (0, 1, 100):
                raise WorksheetError(f"{n.value} is typed into the formula: make it a given, with a name and why")
            self.plain = False
            return Value(Decimal(n.value), None, None, str(n.value), str(n.value))
        if isinstance(n, ast.Constant):
            raise WorksheetError(f"{n.value!r} is typed into the formula: numbers other than 0, 1 and 100 are given, with a name and why")
        if isinstance(n, ast.Name):
            return self.name(n.id, "+" if sign == 1 else "−" if sign == -1 else "used")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FUNCS and not n.keywords:
            return self.call(n.func.id, n.args, sign)
        raise WorksheetError(f"can't use {ast.unparse(n)!r} here")

    def name(self, name: str, how) -> Value:
        kind, x = self.ws.scope.get(name, (None, None))
        if kind == "row":
            self.use(x, how)
            return Value(x.value, x.unit, Counter({x.id: 1}), show_read(x.value, x.unit), cell("row", x.id))
        if kind is None:
            hint = " (a calc can use only those before it)" if name in [c.get("name") for c in self.ws.data["calcs"]] else ""
            raise WorksheetError(f"nothing is named {name!r}{hint}")
        self.plain = False
        self.names.append(name)
        if kind == "given":
            return Value(x["amount"], x["unit"], None, show_read(x["amount"], x["unit"]), cell("given", name))
        v = x.value
        shown = show(v.amount, v.unit) if exact(v.amount) else show(v.amount, v.unit, 6)
        return Value(v.amount, v.unit, v.counts, shown, cell("calc", name))

    def combine(self, op, a: Value, b: Value) -> Value:
        if isinstance(op, (ast.Add, ast.Sub)):
            unit = _same_unit(a, b)
            sub = isinstance(op, ast.Sub)
            amount = a.amount - b.amount if sub else a.amount + b.amount
            counts = None
            if a.counts is not None and b.counts is not None:
                counts = Counter(a.counts)
                for k, c in b.counts.items():
                    counts[k] += -c if sub else c
        elif isinstance(op, ast.Mult):
            if a.unit and b.unit:
                raise WorksheetError("multiplies two amounts of money")
            amount, unit, counts = a.amount * b.amount, a.unit or b.unit, None
        else:
            if b.unit and not a.unit:
                raise WorksheetError("divides a plain number by an amount of money")
            if b.unit and a.unit != b.unit:
                raise WorksheetError(f"mixes {a.unit} and {b.unit}")
            amount, unit, counts = a.amount / b.amount, None if b.unit else a.unit, None
        s, x = OPS[type(op)]
        loose = isinstance(op, ast.Add)
        part = lambda v, k, right: getattr(v, k) if loose or (isinstance(op, ast.Sub) and not right) else _wrap(v, k)
        return Value(amount, unit, counts, f"{part(a, 'shown', False)} {s} {part(b, 'shown', True)}",
                     f"{part(a, 'excel', False)}{x}{part(b, 'excel', True)}", False)

    def call(self, fn: str, args: list, sign) -> Value:
        if fn == "round":
            if len(args) != 2 or not isinstance(args[1], ast.Constant) or args[1].value not in range(0, 9):
                raise WorksheetError("round(x, places)")
            self.plain = False
            v, p = self.value(args[0], None), args[1].value
            return Value(v.amount.quantize(Decimal(1).scaleb(-p), context=PRECISION), v.unit, None,
                         f"round({v.shown}, {p})", f"ROUND({v.excel},{p})")
        if fn == "abs":
            if len(args) != 1:
                raise WorksheetError("abs(x)")
            self.plain = False
            v = self.value(args[0], None)
            return Value(abs(v.amount), v.unit, None, f"abs({v.shown})", f"ABS({v.excel})")
        if not args:
            raise WorksheetError(f"{fn} of what? all, names, or a condition such as category == 'Fees'")
        if fn != "sum":
            self.plain, sign = False, None
        how = {None: "used", 1: "+", -1: "−"}[sign] if fn == "sum" else {"count": "counted", "avg": "averaged"}.get(fn, fn)
        if len(args) == 1 and (isinstance(args[0], (ast.Compare, ast.BoolOp))
                               or (isinstance(args[0], ast.UnaryOp) and isinstance(args[0].op, ast.Not))
                               or (isinstance(args[0], ast.Name) and args[0].id == "all")):
            node = args[0]
            rows = self.ws.rows if isinstance(node, ast.Name) else [r for r in self.ws.rows if self.test(node, r)]
            if not rows:
                self.empty.append(self.say(node))
            rows = self.ws.ordered(rows)
            for r in rows:
                self.use(r, how)
            vs = [Value(r.value, r.unit, Counter({r.id: 1}), show_read(r.value, r.unit), cell("row", r.id)) for r in rows]
        else:
            vs = [self.name(a.id, how) if isinstance(a, ast.Name) else self.value(a, None if fn != "sum" else sign) for a in args]
        shown, excel = [v.shown for v in vs], ",".join(v.excel for v in vs)
        if fn == "count":
            return Value(Decimal(len(vs)), None, None, f"count of {len(vs)}", f"COUNT({excel})" if vs else "0")
        unit = None
        for v in vs:
            unit = _same_unit(Value(Decimal(1), unit), v) if unit else v.unit
        if fn in ("sum", "avg"):
            total = sum((v.amount for v in vs), Decimal(0))
            added = " + ".join(f"({s})" if s.startswith("−") else s for s in shown) or "0"
            counts = Counter()
            for v in vs:
                if v.counts is None:
                    counts = None
                    break
                counts.update(v.counts)
            if fn == "sum":
                return Value(total, unit, counts, added, f"SUM({excel})" if vs else "0", len(vs) < 2)
            if not vs:
                raise WorksheetError("the average of no numbers")
            return Value(total / len(vs), unit, None, f"({added}) ÷ {len(vs)}", f"AVERAGE({excel})", False)
        if not vs:
            raise WorksheetError(f"the {fn} of no numbers")
        pick = min if fn == "min" else max
        return Value(pick(v.amount for v in vs), unit, None, f"{fn}({', '.join(shown)})", f"{fn.upper()}({excel})")

    # conditions

    def test(self, n, row: Row) -> bool:
        if isinstance(n, ast.BoolOp):
            vals = [self.test(v, row) for v in n.values]
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return not self.test(n.operand, row)
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.left, ast.Name):
            key, op, right = n.left.id, n.ops[0], n.comparators[0]
            if key == "amount" and type(op) in COMPARE:
                sub = Evaluator(self.ws, self.calc)
                limit = sub.value(right, None)
                if sub.uses:
                    raise WorksheetError("compare amount with a given value or an earlier calc")
                if row.unit and limit.unit and row.unit != limit.unit:
                    raise WorksheetError(f"compares {row.unit} with {limit.unit}")
                self.names += [x for x in sub.names if x not in self.names]
                return _compare(op, row.value, limit.amount)
            have = self.labels(key)
            mine = row.category if key == "category" else row.fields.get(key, "")
            if isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, (ast.Tuple, ast.List, ast.Set)):
                want = [self.label(x) for x in right.elts]
                for w in want:
                    self.known(key, w, have)
                return (mine in want) == isinstance(op, ast.In)
            if type(op) in COMPARE:
                want = self.label(right)
                if isinstance(op, (ast.Eq, ast.NotEq)):
                    self.known(key, want, have)
                return (mine != "" or isinstance(op, (ast.Eq, ast.NotEq))) and _compare(op, mine, want)
        raise WorksheetError(f"can't use {ast.unparse(n)!r} as a condition: compare category, amount or a field with something")

    def labels(self, key: str) -> set:
        if key == "category":
            return {r.category for r in self.ws.rows}
        have = {r.fields[key] for r in self.ws.rows if key in r.fields}
        if not have:
            raise WorksheetError(f"no row has a field {key!r}")
        return have

    @staticmethod
    def label(n) -> str:
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        raise WorksheetError(f"{ast.unparse(n)!r}: a label is in quotes")

    @staticmethod
    def known(key, want, have):
        if want not in have:            # a typo would otherwise add up to a quiet zero
            raise WorksheetError(f"no row's {key} is {want!r} (there are: {', '.join(sorted(h for h in have if h))})")

    # in words

    def say(self, n, inner=False) -> str:
        if isinstance(n, ast.BinOp):
            chain = isinstance(n.op, (ast.Add, ast.Sub)) and isinstance(n.left, ast.BinOp) and isinstance(n.left.op, (ast.Add, ast.Sub))
            s = f"{self.say(n.left, not chain)} {OPS[type(n.op)][0]} {self.say(n.right, True)}"
            return f"({s})" if inner else s
        if isinstance(n, ast.UnaryOp):
            return ("not " if isinstance(n.op, ast.Not) else "−") + self.say(n.operand, True)
        if isinstance(n, ast.BoolOp):
            s = (" and " if isinstance(n.op, ast.And) else " or ").join(self.say(v, True) for v in n.values)
            return f"({s})" if inner else s
        if isinstance(n, ast.Compare):
            op, right = n.ops[0], n.comparators[0]
            if isinstance(op, (ast.In, ast.NotIn)):
                return f"{n.left.id} is {'not ' if isinstance(op, ast.NotIn) else ''}" + " or ".join(self.say(x) for x in right.elts)
            return f"{self.say(n.left)} {COMPARE[type(op)][0]} {self.say(right)}"
        if isinstance(n, ast.Constant):
            return f"“{n.value}”" if isinstance(n.value, str) else str(n.value)
        if isinstance(n, ast.Name):
            kind, x = self.ws.scope.get(n.id, (None, None))
            if kind == "calc":
                return x.title
            if kind == "row":
                return x.label or x.id
            return (x.get("title") or n.id.replace("_", " ")) if kind == "given" else n.id
        fn, args = n.func.id, n.args
        if fn == "round":
            return f"{self.say(args[0], True)} rounded to {args[1].value} places"
        if fn == "abs":
            return f"{self.say(args[0], True)} without its sign"
        if len(args) == 1 and isinstance(args[0], ast.Name) and args[0].id == "all":
            return f"{SAID[fn]} all the numbers"
        if len(args) == 1 and not isinstance(args[0], ast.Name):
            return f"{SAID[fn]} the numbers whose {self.say(args[0])}"
        return f"{SAID[fn]} " + ", ".join(self.say(a) for a in args)


def _wrap(v: Value, k: str) -> str:
    return getattr(v, k) if v.atom else f"({getattr(v, k)})"


def _same_unit(a: Value, b: Value) -> str | None:
    if a.unit and b.unit and a.unit != b.unit:
        raise WorksheetError(f"mixes {a.unit} and {b.unit}")
    return a.unit or b.unit


def _compare(op, a, b) -> bool:
    return {ast.Eq: a == b, ast.NotEq: a != b, ast.Lt: a < b, ast.LtE: a <= b, ast.Gt: a > b, ast.GtE: a >= b}[type(op)]


def listing(m: Matter, doc: str, pages=None, decimal=".", whole=False) -> list[dict]:
    """Every amount in a document, for a plan: its locator, its line, and which on the line it is. ``row``
    is what is printed beside it, where the text has the line in pieces; ``above`` the label over it."""
    layer = _layer(m, doc)
    text = m.objects.get_text(layer.text)
    a, b = locators.page_range(text, pages) if pages else (0, len(text))
    from .produce import geometry
    geo = geometry(m, layer.id)
    layout = Layout(geo, text)
    out, on, flat = [], {}, lambda s: " ".join(s.split())
    for x in layout.find(a, b, decimal, whole):
        ln = line_of(text, x["start"], x["end"])
        on.setdefault(ln, []).append(x)
        mine = [g for g in geo if g["start"] < x["end"] and x["start"] < g["end"]]
        row, over = layout.beside(mine)
        line, row = text[ln[0]:ln[1]], layout.say(row)
        odd = any(g.get("conf") is not None and g["conf"] < LOW_CONFIDENCE for g in mine)
        out.append({"loc": f"doc:{doc[7:23]}@{layer.id[7:23]}#char={x['start']},{x['end']}", "text": text[x["start"]:x["end"]],
                    "value": None if x["value"] is None else format(x["value"], "f"), "page": locators.page_of(text, x["start"]),
                    "n": len(on[ln]), "line": line,
                    **({"row": row} if row and flat(row) != flat(line) else {}), **({"above": layout.say(over)} if over else {}),
                    **({"unreadable": "looks like an amount OCR garbled: look at the page (view open), then give read_as"} if x["value"] is None else {}),
                    **({"ocr_unsure": True} if odd else {})})
    odd = [x for x in out if x["value"] is None]
    if decimal == "." and len(odd) > 1 and all(re.fullmatch(r"(?:\d{1,3}\.)*\d+,\d\d", x["text"]) for x in odd):
        for x in odd:
            x["unreadable"] = "a comma for the decimals? find again with --decimal ,"
    span = (pages, pages) if isinstance(pages, int) else pages or (1, None)
    for s in unread_spots(m, doc, geo, *span):
        row, over = layout.beside([{"page": s.page, "box": list(s.box)}])
        x, y, w, h = s.select["xywh"]
        out.append({"loc": f"doc:{doc[7:23]}#page={s.page}&xywh={x},{y},{w},{h}", "page": s.page, "value": None, "row": layout.say(row),
                    "unread": "print OCR made nothing of: look at it (view open). If it's an amount, use this loc, with read_as"})
    return out
