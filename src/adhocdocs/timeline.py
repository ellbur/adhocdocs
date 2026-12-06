"""The timeline display: a list file's items laid out by date, in lanes.

It renders static HTML for a web pane, like the list display, so the
viewer treats each item as any ``data-locator`` element: click or j/k
selects, a linked document pane follows, and tag keys tag. Items run in
date order whatever the list's order (their DOM and sequence order too),
so stepping walks through time.

An item's date is its list field ``date`` when it has one, else the
document's date. ``YYYY-MM`` and ``YYYY`` are allowed, for entries known
only to the month or year. Its label is the field ``event`` (or
``label``), else the email subject or the document name. So a chronology
is a list file whose items carry ``{"fields": {"date": …, "event": …}}``
and a locator to the evidence for each entry. ``"undated": true`` means
undated, with no falling back to the document's date (a fact the document
shows, not one that happened when it was written); ``"date_from":
"document"`` marks an item placed at its document's date as approximate.
``graph timeline`` makes such a list from an entity's links.

Lanes: the list's own groups (``analyze threads --list`` groups by
thread), or a document field (custodian, sender, kind), or none. Long
stretches with nothing in them are cut out of the axis and shown as a
break, so documents years apart don't spread over a mile of screen. Items
without a date are listed after the timeline.

Two layouts (#128), the viewer's switch between them: vertical, the
default (a pane is often tall and narrow), where time runs down the page
and lanes are columns, and a day with several items is drawn taller,
so they stack under it instead of overlapping; and horizontal, where time
runs across and lanes are bands. Each item is in the HTML once, with its
place in both (CSS variables), so selecting and stepping work the same in
either.
"""

import base64
import html
from datetime import date, timedelta

from . import lists, locators

SCALES = {"day": 140.0, "week": 24.0, "month": 5.0, "year": 0.5}     # pixels per day
LANES = ("group", "custodian", "from", "kind", "none")
MAX_WIDTH = 2400        # "auto" picks the finest scale that fits in this
CHIP_W, ROW_H, LABEL_W, BREAK_W, AXIS_H = 150, 22, 120, 56, 30
# vertical: the date column's width, a column's, its lane label's height, a break's height
V_AXIS_W, V_COL_W, V_HEAD_H, V_BREAK_H, V_GAP = 100, 210, 26, 34, 600
MAX_ITEMS = 5000


def parse_date(v) -> date | None:
    if not v:
        return None
    s = str(v)
    for n, fill in ((10, ""), (7, "-01"), (4, "-01-01")):
        try:
            return date.fromisoformat(s[:n] + fill)
        except ValueError:
            continue
    return None


def entries(m, path, lanes: str) -> tuple[dict, list[dict]]:
    """The list's items with a date, label, lane and tooltip each, in date
    order. ``path`` is a list file, or its ``(header, items)``."""
    from .index import open_index
    header, items = path if isinstance(path, tuple) else lists.read(path)
    fx = open_index(m, "fields")
    fx.update()
    rows = fx.rows()
    if lanes == "auto":
        lanes = "group" if any(it.get("group") for it in items) else "custodian"
    out = []
    for i, it in enumerate(items):
        loc = it["loc"] if isinstance(it["loc"], str) else locators.format(it["loc"])
        row = rows.get(locators.parse(loc)["doc"], {})
        f = it.get("fields") or {}
        when = None if f.get("undated") else parse_date(f.get("date")) or parse_date(row.get("date"))
        approx = (bool(f.get("date")) and len(str(f["date"])) < 10           # known to the month or year only
                  or f.get("date_from") == "document" and when is not None)  # placed at its evidence's date
        label = f.get("event") or f.get("label") or row.get("subject") or row.get("name") or loc[4:20]
        lane = {"group": it.get("group"), "custodian": row.get("custodian"), "kind": row.get("kind"),
                "from": (row.get("from") or [None])[0], "none": ""}[lanes]
        tip = " · ".join(str(x) for x in (f.get("date") or (row.get("date") or "")[:10], row.get("name"),
                                          row.get("custodian")) if x)
        if f.get("event") or f.get("label"):
            tip += "\n" + str(label)
        if f.get("date_from") == "document" and when is not None:
            tip += "\n(undated: shown at its evidence's date)"
        if f.get("summary"):
            tip += "\n" + str(f["summary"])
        out.append({"loc": loc, "date": when, "label": str(label), "lane": lane if lane is not None else "(none)",
                    "kind": row.get("kind") or "", "tip": tip, "order": i, "approx": approx})
    out.sort(key=lambda e: (e["date"] is None, e["date"] or date.min, e["order"]))
    return {**header, "lanes": lanes}, out


def segments(dates: list[date], px: float) -> list[tuple[date, date]]:
    """Runs of dates with no gap wider than a screen or so; the axis breaks between them."""
    gap_px = 600
    segs = []
    for d in dates:
        if segs and (d - segs[-1][1]).days * px <= gap_px:
            segs[-1][1] = d
        else:
            segs.append([d, d])
    return [(a, b) for a, b in segs]


def seg_width(a: date, b: date, px: float) -> float:
    """A segment's span, plus room for an item at its last date."""
    return (b - a).days * px + CHIP_W + 8


def width_of(segs, px) -> float:
    return sum(seg_width(a, b, px) for a, b in segs) + BREAK_W * (len(segs) - 1)


def choose_scale(dates, scale: str) -> float:
    """The finest scale that fits, without cutting the axis into so many
    pieces that the distances between dates stop meaning anything."""
    if scale != "auto":
        return SCALES[scale]
    pieces = max(3, len(set(dates)) // 4)
    for name in ("day", "week", "month", "year"):
        segs = segments(dates, SCALES[name])
        if width_of(segs, SCALES[name]) <= MAX_WIDTH and len(segs) <= pieces:
            return SCALES[name]
    return SCALES["year"]


def _span(days: int) -> str:
    if days >= 730:
        return f"{days // 365} yr"
    if days >= 60:
        return f"{days // 30} mo"
    return f"{days} d"


def _ticks(a: date, b: date, px: float):
    """(date, label) ticks for a segment, at a spacing that suits the scale."""
    if px >= 60:
        step, fmt = "day", "%b %-d"
    elif px >= 8:
        step, fmt = "week", "%b %-d"
    elif px >= 1.5:
        step, fmt = "month", "%b %Y"
    else:
        step, fmt = "year", "%Y"
    d = a
    if step == "week":
        d = a - timedelta(days=a.weekday())
    elif step == "month":
        d = a.replace(day=1)
    elif step == "year":
        d = a.replace(month=1, day=1)
    yield a, a.strftime("%b %-d, %Y" if step in ("day", "week") else fmt)     # where the segment starts
    while d <= b:
        if d > a:
            yield d, d.strftime(fmt)
        if step == "day":
            d += timedelta(days=1)
        elif step == "week":
            d += timedelta(days=7)
        elif step == "month":
            d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        else:
            d = d.replace(year=d.year + 1)


def vertical(dated: list[dict], lane_names: list, px: float) -> dict:
    """The vertical layout: each item's (vx, vy), the date ticks, breaks and size.

    A day is at least as tall as its items, stacked in their lane's column, so a busy day pushes
    the next one down: the distance between days is the scale's, or more where it has to be. A
    gap of more than ``V_GAP`` pixels is cut out, as in the horizontal layout."""
    col = {ln: V_AXIS_W + i * V_COL_W for i, ln in enumerate(lane_names)}
    days = list(dict.fromkeys(e["date"] for e in dated))
    count: dict = {}
    for e in dated:
        k = (e["date"], e["lane"])
        e["k"] = count.get(k, 0)
        count[k] = e["k"] + 1
    need = {d: 0 for d in days}
    for (d, _), n in count.items():
        need[d] = max(need[d], n * ROW_H + 4)
    y_of, runs, breaks = {}, [], []
    y = end = V_HEAD_H + 8
    prev = None
    for d in days:
        if prev is not None:
            gap = (d - prev).days * px
            if gap > V_GAP:
                breaks.append((end, (d - prev).days))
                y = end + V_BREAK_H
                runs.append([d])
            else:
                y = max(y + gap, end)
                runs[-1].append(d)
        else:
            runs.append([d])
        y_of[d] = y
        end = y + need[d]
        prev = d
    for e in dated:
        e["vx"], e["vy"] = col[e["lane"]], y_of[e["date"]] + e["k"] * ROW_H

    def at(d, run):          # a date between two of the run's days: in proportion
        for a, b in zip(run, run[1:]):
            if a <= d <= b:
                return y_of[a] + (y_of[b] - y_of[a]) * (d - a).days / max(1, (b - a).days)
        return y_of[run[0]] if d <= run[0] else y_of[run[-1]]
    ticks, last = [], -1e9
    for run in runs:
        for d, text in _ticks(run[0], run[-1], px):
            ty = at(d, run)
            if ty - last >= 18:
                ticks.append((ty, text))
                last = ty
    return {"ticks": ticks, "breaks": breaks, "width": V_AXIS_W + max(1, len(lane_names)) * V_COL_W + 10,
            "height": end + 20, "col": col}


def timeline_html(m, path, lanes="auto", scale="auto", title=None) -> tuple[dict, list[str], dict]:
    """(files, sequence, summary): the pane's HTML, its items' locators in
    date order, and what was shown. ``path`` is a list file, or its
    ``(header, items)``."""
    header, es = entries(m, path, lanes)
    truncated = len(es) > MAX_ITEMS
    es = es[:MAX_ITEMS]
    dated = [e for e in es if e["date"]]
    undated = [e for e in es if not e["date"]]
    px = choose_scale([e["date"] for e in dated], scale) if dated else SCALES["month"]
    segs = segments([e["date"] for e in dated], px)

    # x for a date: its segment's start plus days into it, with breaks between segments
    starts, x0 = [], LABEL_W
    for a, b in segs:
        starts.append(x0)
        x0 += seg_width(a, b, px) + BREAK_W
    width = x0 - BREAK_W + 20 if segs else LABEL_W + 200

    def x_of(d):
        for (a, b), s in zip(segs, starts):
            if a <= d <= b:
                return s + (d - a).days * px
        raise ValueError(d)

    # lanes in order of first appearance; within a lane, items stack into rows where they'd overlap
    lane_names = list(dict.fromkeys(e["lane"] for e in dated))
    rows_end = {ln: [] for ln in lane_names}
    for e in dated:
        e["x"] = x_of(e["date"])
        ends = rows_end[e["lane"]]
        r = next((i for i, end in enumerate(ends) if end <= e["x"]), len(ends))
        if r == len(ends):
            ends.append(0)
        ends[r] = e["x"] + CHIP_W + 4
        e["row"] = r
    lane_top, y = {}, 0
    for ln in lane_names:
        lane_top[ln] = y
        y += max(1, len(rows_end[ln])) * ROW_H + 10
    height = y
    v = vertical(dated, lane_names, px)

    out = [f"<h2>{html.escape(title or header.get('title') or 'Timeline')}</h2>"]
    span = f"{dated[0]['date']} – {dated[-1]['date']}" if dated else "no dates"
    lanes_note = "" if header["lanes"] == "none" else f" · lanes: {html.escape(header['lanes'])}"
    out.append(f'<p class="adhoc-query">{len(es)} items · {span}{lanes_note}'
               + (f" · {len(undated)} undated" if undated else "")
               + (f" · only the first {MAX_ITEMS}" if truncated else "") + "</p>")
    # the viewer's switch (shell.js: data-tl-orient), and the timeline in both layouts; vertical unless it's told otherwise
    out.append('<p class="adhoc-tl-orient"><button data-tl-orient="v" title="Time runs down the page">Vertical</button>'
               '<button data-tl-orient="h" title="Time runs across the page">Horizontal</button></p>')
    out.append(f'<div class="adhoc-tl" data-orient="v" style="--w:{width:.0f}px;--h:{height}px;'
               f'--vw:{v["width"]:.0f}px;--vh:{v["height"]:.0f}px">')
    out.append(f'<div class="adhoc-tl-axis h" style="width:{width:.0f}px;height:{AXIS_H}px">')
    last = -1e9
    for (a, b), s in zip(segs, starts):
        for d, text in _ticks(a, b, px):
            x = s + (d - a).days * px
            if x - last >= 70:
                out.append(f'<span class="adhoc-tl-tick" style="left:{x:.0f}px">{html.escape(text)}</span>')
                last = x
    out.append("</div>")
    out.append('<div class="adhoc-tlv-head v">' + "".join(
        f'<span class="adhoc-tl-lanelabel" style="left:{v["col"][ln]}px" title="{html.escape(str(ln))}">'
        f'{"" if header["lanes"] == "none" else html.escape(str(ln))}</span>' for ln in lane_names) + "</div>")
    out.append('<div class="adhoc-tl-body">')
    for ln in lane_names:
        h = max(1, len(rows_end[ln])) * ROW_H + 10
        label = "" if header["lanes"] == "none" else html.escape(str(ln))
        out.append(f'<div class="adhoc-tl-lane h" style="top:{lane_top[ln]}px;height:{h}px;width:{width:.0f}px">'
                   f'<span class="adhoc-tl-lanelabel" title="{label}">{label}</span></div>')
    for (a, b), (c, d), s in zip(segs, segs[1:], starts[1:]):
        out.append(f'<div class="adhoc-tl-break h" style="left:{s - BREAK_W + 4:.0f}px;height:{height}px">'
                   f'<span>{_span((c - b).days)}</span></div>')
    for i, ln in enumerate(lane_names):
        out.append(f'<div class="adhoc-tlv-col v" style="left:{v["col"][ln] - 4}px;height:{v["height"]:.0f}px"></div>')
    for ty, text in v["ticks"]:
        out.append(f'<span class="adhoc-tlv-tick v" style="top:{ty:.0f}px">{html.escape(text)}</span>')
    for by, days in v["breaks"]:
        out.append(f'<div class="adhoc-tlv-break v" style="top:{by + 4:.0f}px;width:{v["width"]:.0f}px">'
                   f'<span>{_span(days)}</span></div>')
    for e in dated:
        top = lane_top[e["lane"]] + 5 + e["row"] * ROW_H
        cls = f'adhoc-tl-item kind-{html.escape(e["kind"])}' + (" approx" if e["approx"] else "")
        out.append(f'<div class="{cls}" data-locator="{html.escape(e["loc"])}" '
                   f'title="{html.escape(e["tip"])}" style="--x:{e["x"]:.0f}px;--y:{top}px;--vx:{e["vx"]}px;--vy:{e["vy"]:.0f}px">'
                   f'{html.escape(e["label"])}</div>')
    out.append("</div></div>")
    if undated:
        out.append(f'<h3 class="adhoc-tl-undated-h">Undated ({len(undated)})</h3><div class="adhoc-tl-undated">')
        for e in undated:
            out.append(f'<span class="adhoc-tl-item kind-{html.escape(e["kind"])}" data-locator="{html.escape(e["loc"])}" '
                       f'title="{html.escape(e["tip"])}">{html.escape(e["label"])}</span>')
        out.append("</div>")
    files = {"index.html": base64.b64encode("\n".join(out).encode()).decode()}
    summary = {"items": len(es), "truncated": truncated, "dated": len(dated), "undated": len(undated), "lanes": header["lanes"],
               "lane_names": lane_names, "segments": [[str(a), str(b)] for a, b in segs],
               "px_per_day": px, "width": round(width), "vertical": {"width": round(v["width"]), "height": round(v["height"])}}
    return files, [e["loc"] for e in es], summary
