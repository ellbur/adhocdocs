"""Exploring a matter room by room (docs/EXPLORE.md).

A **map** is a file in the workspace, ``explore/NAME.map.jsonl``: a header
line, then one line per **room**. A room is something to stand in (an
entity, a person from the email headers, a document, an issue, a search, a
list or an open question) with its **exits**, the rooms next to it.

The map isn't drawn in advance. Claude starts it with a few anchors
(``view explore new``); the user walks it in the viewer, and when they say
"explore this", Claude reads where they are (``view explore state``) and
adds rooms there (``view explore add``). Every change is shown again in the
same pane, which keeps the user's place.

Exits come from what the matter records (the graph: links, evidence,
filings; email headers; how documents relate; a search's or list's
documents) and from Claude, who can join any two rooms. A room whose exits
haven't been filled is **unexplored**: it can be entered, and is where to
ask Claude to go on.

So that a growing map never crowds the display, a room is shown with only
its own exits in full (the first few of each kind, the rest folded). Rooms
two steps away are only a count on the exit that leads to them, and the
rest of the map is one folded line. The viewer shows one room at a time
and keeps the path (``data-rooms``, shell.js).

Room lines: ``{"room", "kind", "ref", "title", "sub", "note", "by",
"explored", "exits": [{"to", "rel", "by"}], "added"}``.
"""

import base64
import contextlib
import functools
import hashlib
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .matter import Matter
from .portable import locked

KINDS = ("lobby", "entity", "person", "doc", "issue", "search", "list", "question", "cluster")
EXITS_FILLED = 24       # exits taken from the matter for one room; Claude can add more
MATTER_MAX = 200        # a search's or list's documents looked at, at most


class ExploreError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(s: str, n: int = 48) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:n] or "x"


def path_of(m: Matter, name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]*", name):
        raise ExploreError(f"bad map name {name!r}: letters, digits, '.', '-' and '_'")
    return Path(m.workspace) / "explore" / f"{name}.map.jsonl"


def names(m: Matter) -> list[str]:
    d = Path(m.workspace) / "explore"
    return sorted(p.name.removesuffix(".map.jsonl") for p in d.glob("*.map.jsonl")) if d.is_dir() else []


@contextlib.contextmanager
def lock(m: Matter, name: str):
    """Hold the map while reading, changing and saving it. Claude (``view
    explore``) and the viewer's workers (worker.py) change one map at once:
    each takes this, loads the map fresh and saves before letting go, so
    neither saves over what the other added."""
    p = path_of(m, name).with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a+b") as f, locked(f):
        yield


def _locked(fn):
    @functools.wraps(fn)
    def run(m, name, *a, **kw):
        with lock(m, name):
            return fn(m, name, *a, **kw)
    return run


def load(m: Matter, name: str) -> tuple[dict, dict]:
    p = path_of(m, name)
    if not p.exists():
        raise ExploreError(f"no map {name!r}" + (f"; maps: {', '.join(names(m))}" if names(m) else "; make one with view explore new"))
    lines = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    return lines[0], {r["room"]: r for r in lines[1:]}


def save(m: Matter, name: str, header: dict, rooms: dict):
    p = path_of(m, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    header["modified"] = _now()
    text = "\n".join(json.dumps(x, ensure_ascii=False) for x in [header, *rooms.values()]) + "\n"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(p)


def free_name(m: Matter, base: str) -> str:
    """``base``, or ``base-2``… if a map has that name."""
    have = set(names(m))
    return next(n for n in (base if i == 1 else f"{base}-{i}" for i in range(1, 10000)) if n not in have)


def branch(m: Matter, name: str, room: str, by: str) -> tuple[str, str]:
    """A new map from a room of another (#131): a copy of the map, every room Claude and the
    agents added and described, whose lobby leads only to ``room``, and titled for it. The two
    maps go their own ways from here. Returns (the new map, the room)."""
    with lock(m, name):
        header, rooms = load(m, name)
    r = find(rooms, room)
    if r is None:
        raise ExploreError(f"no room {room!r} in map {name}")
    rooms = json.loads(json.dumps(rooms))           # a copy: nothing shared with the old map's dicts
    for x in rooms.values():                        # an agent at work writes to the old map, not this one
        x["work"] = {k: w for k, w in (x.get("work") or {}).items() if w.get("state") != "running"}
        if not x["work"]:
            del x["work"]
    lobby = rooms["lobby"]
    lobby.update(exits=[], note=f"From the map “{header.get('title') or name}”", by=by, title="Where to start")
    if r["room"] != "lobby":
        _join(lobby, rooms[r["room"]], None, by)
    new_name = free_name(m, _slug(r["title"], 40))
    out = {"map": new_name, "title": r["title"], "created": _now(), "by": by, "from": {"map": name, "room": r["room"]}}
    with lock(m, new_name):
        save(m, new_name, out, rooms)
    return new_name, r["room"]


# -- what the matter knows ------------------------------------------------------------------

class Ctx:
    """The matter's graph, document fields and email headers, loaded once."""

    def __init__(self, m: Matter, by: str = "claude"):
        self.m, self.by = m, by
        self._ann = self._g = self._rows = self._mail = None

    @property
    def ann(self):
        if self._ann is None:
            from .annotations import Annotations
            self._ann = Annotations.load(self.m)
        return self._ann

    @property
    def g(self):
        if self._g is None:
            from . import graph
            self._g = graph.load(self.m, ann=self.ann)
        return self._g

    @property
    def rows(self) -> dict:
        if self._rows is None:
            from . import graph
            self._rows = graph._doc_rows(self.m)
        return self._rows

    @property
    def mail(self) -> dict:
        """address -> {"name", "sent": [doc], "received": [doc]}, newest first."""
        if self._mail is None:
            mail: dict[str, dict] = {}
            live = set(self.m.state.live_documents())
            emails = sorted(((d, r) for d, r in self.rows.items() if r.get("kind") == "email" and d in live),
                            key=lambda x: str(x[1].get("date") or ""), reverse=True)
            for d, r in emails:
                md = {}
                if d in self.m.state.metadata:
                    md = self.m.objects.get_object(self.m.state.metadata[d])
                for field, box in (("from", "sent"), ("to", "received"), ("cc", "received"), ("bcc", "received")):
                    addrs, names_ = r.get(field) or md.get(field) or [], md.get(f"{field}_names") or []
                    for i, a in enumerate(addrs):
                        x = mail.setdefault(a.lower(), {"name": None, "sent": [], "received": []})
                        if not x["name"] and i < len(names_) and names_[i]:
                            x["name"] = names_[i]
                        if d not in x[box]:
                            x[box].append(d)
            self._mail = mail
        return self._mail

    def doc_title(self, d: str) -> str:
        from . import graph
        return graph.doc_label(self.m, self.rows, d)

    def doc_sub(self, d: str) -> str:
        r = self.rows.get(d) or {}
        who = ""
        if r.get("from"):
            a = r["from"][0].lower()
            who = "from " + (self.mail.get(a, {}).get("name") or a)
        return " · ".join(x for x in (r.get("kind"), str(r.get("date") or "")[:10], who, r.get("custodian")) if x)


def describe(ctx: Ctx, ref: str, title: str | None = None) -> dict:
    """A room for ``ref``, without exits: ``search:QUERY``, ``list:FILE``,
    ``question:TEXT``, ``issue:NAME``, an email address (``person:`` optional),
    or an entity or document as ``graph`` names them."""
    m = ctx.m
    ref = ref.strip()
    if ref.startswith("search:"):
        q = ref[7:].strip()
        return {"room": "search-" + hashlib.sha1(q.encode()).hexdigest()[:8], "kind": "search", "ref": "search:" + q,
                "title": title or f"Search: {q}", "sub": "a keyword search"}
    if ref.startswith("list:"):
        from . import lists
        f = Path(ref[5:]).expanduser()
        if not f.is_absolute():
            f = (Path(m.workspace) / f) if (Path(m.workspace) / f).exists() else f.resolve()
        header, items = lists.read(f)
        try:
            rel = str(f.resolve().relative_to(Path(m.workspace).resolve()))
        except ValueError:
            rel = str(f.resolve())
        return {"room": "list-" + _slug(Path(rel).name.removesuffix(".jsonl").removesuffix(".list")), "kind": "list",
                "ref": "list:" + rel, "title": title or header.get("title") or Path(rel).stem,
                "sub": f"a list of {len(items)} item{'s' * (len(items) != 1)}"}
    if ref.startswith("question:"):
        q = ref[9:].strip()
        return {"room": "q-" + _slug(q), "kind": "question", "ref": "question:" + q, "title": title or q,
                "sub": "an open question"}
    if ref.startswith(("issue:", "facet:")):
        name = ref.partition(":")[2].strip()
        if name not in ctx.ann.facets:
            raise ExploreError(f"no issue {name!r}" + (f"; issues: {', '.join(ctx.ann.facets)}" if ctx.ann.facets else ""))
        return {"room": "issue-" + _slug(name), "kind": "issue", "ref": "issue:" + name, "title": title or name,
                "sub": "an issue (facet)"}
    addr = ref.removeprefix("person:").strip()
    if "@" in addr and " " not in addr:
        a = addr.lower()
        if a not in ctx.mail and not any(a in {s.lower() for s in e.get("aliases") or []} for e in ctx.ann.entities.values()):
            local, _, domain = a.partition("@")
            words = [w for w in re.split(r"[._+-]", local) if len(w) >= 3]
            near = sorted(k for k, v in ctx.mail.items() if k.endswith("@" + domain)
                          and any(w[:4] in (k + " " + (v["name"] or "")).lower() for w in words))[:5]
            raise ExploreError(f"no email to or from {a}" + (f"; did you mean {', '.join(near)}?" if near else ""))
        x = ctx.mail.get(a, {"name": None, "sent": [], "received": []})
        sub = ", ".join(s for s in (f"{len(x['sent'])} sent" if x["sent"] else "",
                                    f"{len(x['received'])} received" if x["received"] else "") if s) or "no emails"
        return {"room": "person-" + _slug(a, 64), "kind": "person", "ref": "person:" + a,
                "title": title or x["name"] or a, "sub": (a + " · " if x["name"] else "") + sub}
    from . import graph
    try:
        nid = graph.resolve(m, ctx.g, ref, ctx.ann)
    except KeyError as e:
        raise ExploreError(str(e).strip('"'))
    n = ctx.g.nodes[nid]
    if nid.startswith("entity:"):
        summary = n.get("summary") or ""
        return {"room": "ent-" + _slug(n["entity"], 64), "kind": "entity", "ref": nid, "title": title or n["label"],
                "sub": " · ".join(x for x in (n.get("kind"), summary[:120] + ("…" if len(summary) > 120 else "")) if x)}
    if nid.startswith("doc:"):
        d = n["doc"]
        return {"room": "doc-" + d.removeprefix("sha256:")[:12], "kind": "doc", "ref": "doc:" + d,
                "title": title or ctx.doc_title(d), "sub": ctx.doc_sub(d)}
    raise ExploreError(f"{ref!r} is a link: explore the entities it joins")


def neighbours(ctx: Ctx, room: dict, rooms: dict | None = None) -> list[tuple[str, str]]:
    """What the matter records next to a room, as (ref, relation): what touches the rooms already on the map first (an email
    between two people on it before one about the coffee machine), then in
    the order the matter gives (strongest, or newest)."""
    m, kind, ref = ctx.m, room["kind"], room["ref"]
    out: list[tuple[str, str]] = []
    if kind == "entity":
        g, nid = ctx.g, ref
        for e in g.incident(nid):
            o = g.other(e, nid)
            if e["kind"] == "link":
                out.append((o, e["rel"] if e["from"] == nid else f"{e['rel']} (them)"))
        for e in g.incident(nid, ("see",)):
            out.append((g.other(e, nid), "evidence"))
        for f in g.nodes[nid].get("facets") or []:
            out.append(("issue:" + f, "filed under"))
        aliases = g.nodes[nid].get("aliases") or []
        for a in aliases:
            if "@" in a and " " not in a.strip() and a.lower() in ctx.mail:
                out.append(("person:" + a.lower(), "email address"))
        try:
            from . import entities as entmod
            ent = next(x for x in ctx.ann.entities.values() if f"entity:{x['entity']}" == nid)
            per: dict[str, int] = {}
            for x in entmod.mentions(m, [ent]):
                per[x["loc"]["doc"]] = per.get(x["loc"]["doc"], 0) + 1
            for d, n in sorted(per.items(), key=lambda kv: -kv[1])[:10]:
                out.append(("doc:" + d, f"names it ×{n}"))
        except Exception:          # no entities index: the recorded evidence is enough
            pass
    elif kind == "doc":
        d = ref.removeprefix("doc:")
        r = ctx.rows.get(d) or {}
        for field, rel in (("from", "from"), ("to", "to"), ("cc", "cc")):
            for a in r.get(field) or []:
                out.append(("person:" + a.lower(), rel))
        for ln in ctx.ann.links.values():
            if any(t.get("doc") == d for t in ln.get("see") or []):
                out.append((f"entity:{ln['from']}", f"{ln['rel']} (shown here)"))
                out.append((f"entity:{ln['to']}", f"{ln['rel']} (shown here)"))
        for e in ctx.ann.entities.values():
            if any(t.get("doc") == d for t in e.get("see") or []):
                out.append((f"entity:{e['entity']}", "rests on this"))
        try:
            from . import graph
            g = graph.Graph()
            g.node(ref, type="doc", doc=d, label="", loc=ref)
            graph.add_doc_links(m, g, hops=1)
            for e in g.incident(ref):
                mine = e["from"] == ref            # family: parent → attachment; reply, quotes: the later → the earlier
                rel = {"family": ("attachment", "attached to"), "reply": ("replied to", "reply"),
                       "quotes": ("quoted", "quotes it")}.get(e["kind"], (e["kind"], e["kind"]))
                out.append((g.other(e, ref), rel[0] if mine else rel[1]))
        except Exception:          # no near-duplicate index yet
            pass
    elif kind == "person":
        a = ref.removeprefix("person:")
        x = ctx.mail.get(a)
        if x:
            counts: dict[str, int] = {}
            for d in x["sent"] + x["received"]:
                r = ctx.rows.get(d) or {}
                for o in (r.get("from") or []) + (r.get("to") or []) + (r.get("cc") or []):
                    if o.lower() != a:
                        counts[o.lower()] = counts.get(o.lower(), 0) + 1
            for o, n in sorted(counts.items(), key=lambda kv: -kv[1])[:8]:
                out.append(("person:" + o, f"emailed ×{n}"))
            for d in x["sent"][:40]:
                out.append(("doc:" + d, "sent"))
            for d in x["received"][:40]:
                out.append(("doc:" + d, "received"))
        for e in ctx.ann.entities.values():
            if a in {s.lower() for s in e.get("aliases") or []}:
                out.insert(0, (f"entity:{e['entity']}", "is"))
    elif kind == "issue":
        f = ref.removeprefix("issue:")
        for e in ctx.ann.entities.values():
            if ctx.ann.in_facet(f, {"entity": e["entity"]}):
                out.append((f"entity:{e['entity']}", "filed here"))
        for ln in ctx.ann.links.values():
            if ctx.ann.in_facet(f, {"link": ln["link"]}):
                out += [(f"entity:{ln['from']}", ln["rel"]), (f"entity:{ln['to']}", f"{ln['rel']} (them)")]
    elif kind == "search":
        from .search import Options, Searcher
        s = Searcher(m, Options(by="doc"))
        _, items = s.finish(*s.keyword(ref.removeprefix("search:")))
        from . import locators
        for it in items[:MATTER_MAX]:
            out.append(("doc:" + locators.parse(it["loc"])["doc"], "found"))
    elif kind == "list":
        from . import lists, locators
        _, items = lists.read(Path(m.workspace) / ref.removeprefix("list:"))
        for it in items[:MATTER_MAX]:
            loc = it["loc"] if isinstance(it["loc"], str) else locators.format(it["loc"])
            out.append(("doc:" + locators.parse(loc)["doc"], (it.get("fields") or {}).get("why") or "in the list"))
    seen, uniq = set(), []
    for x in out:
        if x[0] not in seen and x[0] != ref:
            seen.add(x[0])
            uniq.append(x)
    if rooms:
        on_map = {r["ref"] for r in rooms.values()}

        def touches(x):
            ref_ = x[0]
            score = 2 if ref_ in on_map else 0
            if ref_.startswith("doc:"):
                r = ctx.rows.get(ref_[4:]) or {}
                score += sum(1 for a in (r.get("from") or []) + (r.get("to") or []) + (r.get("cc") or [])
                             if "person:" + a.lower() in on_map and "person:" + a.lower() != ref)
            return -score
        uniq.sort(key=touches)          # stable: ties keep the matter's order
    return uniq


# -- changing a map ---------------------------------------------------------------------------

def find(rooms: dict, key: str) -> dict | None:
    """A room by its ID, or by what it refers to."""
    if key in rooms:
        return rooms[key]
    k = key.strip()
    if re.fullmatch(r"(doc:)?(sha256:)?[0-9a-f]{8,64}", k):           # a document by its hash or a prefix of it
        h = k.removeprefix("doc:").removeprefix("sha256:")
        hits = [r for r in rooms.values() if r["ref"].startswith("doc:sha256:" + h)]
        if len(hits) == 1:
            return hits[0]
    return next((r for r in rooms.values() if r["ref"] in (k, "doc:" + k.removeprefix("doc:"), "person:" + k.lower())), None)


def _join(a: dict, b: dict, rel: str | None, by: str):
    if a["room"] == b["room"]:
        return
    if any(x["to"] == b["room"] for x in a["exits"]):
        if rel:
            next(x for x in a["exits"] if x["to"] == b["room"])["rel"] = rel
        return
    if any(x["to"] == a["room"] for x in b["exits"]):
        return                        # joined the other way already: exits are walked both ways
    a["exits"].append({"to": b["room"], **({"rel": rel} if rel else {}), "by": by})


def room_for(ctx: Ctx, rooms: dict, ref: str, title: str | None = None) -> dict:
    """The room ``ref`` names, made (unexplored) if the map hasn't one."""
    have = find(rooms, ref)
    if have:
        return have
    r = describe(ctx, ref, title)
    if r["room"] in rooms:
        return rooms[r["room"]]
    r.update(note=None, by=ctx.by, explored=False, exits=[], added=_now())
    rooms[r["room"]] = r
    return r


def _kind_of(ref: str) -> str:
    k = ref.split(":", 1)[0]
    return k if k in KINDS else "entity"


def _cell_of(ref: str) -> str:
    return SIDE.get(_kind_of(ref), "top")


def _joined(rooms: dict, room: dict) -> set[str]:
    """The refs a room already has exits to, either way."""
    rid = room["room"]
    out = {rooms[x["to"]]["ref"] for x in room["exits"] if x["to"] in rooms}
    out |= {r["ref"] for r in rooms.values() if any(x["to"] == rid for x in r["exits"])}
    return out


def _take(ctx: Ctx, rooms: dict, room: dict, cands: list[tuple[str, str]], limit: int) -> int:
    """Join the first ``limit`` candidates the room isn't joined to yet, and
    record in room["more"] how many of each cell's are left in the matter."""
    have = _joined(rooms, room) | {room["ref"]}
    left = [c for c in cands if c[0] not in have]
    added = 0
    rest: dict[str, int] = {}
    for ref, rel in left:
        if added >= limit:
            rest[_cell_of(ref)] = rest.get(_cell_of(ref), 0) + 1
            continue
        try:
            other = room_for(ctx, rooms, ref)
        except (ExploreError, KeyError):
            continue
        _join(room, other, rel, "matter")
        added += 1
    room["more"] = rest
    return added


def doc_dates(ctx: Ctx, ref: str) -> list[dict]:
    """A document's own date and the dates written in it, for its room's
    timeline: {date, until?, what, loc?, own?, by}. Only dates to the day or
    month: a bare year would stretch the timeline and say little."""
    from . import dates
    try:
        x = dates.doc_mentions(ctx.m, ref.removeprefix("doc:"))
    except Exception:           # no text, no index: no dates, not a broken room
        return []
    out = []
    if x.get("dated"):
        out.append({"date": x["dated"]["date"][:10], "what": x["dated"]["source"], "own": True, "by": "matter"})
    for d in x["mentions"]:
        if not d.get("date") or len(d["date"]) < 7 or d.get("precision") == "year":
            continue
        out.append({"date": d["date"][:10], **({"until": d["until"][:10]} if d.get("until") else {}),
                    "what": d["form"] + (f" (quoting {d['header']['who']})" if (d.get("header") or {}).get("who") else ""),
                    "loc": d["loc"], "by": "matter"})
    return out


def fill(ctx: Ctx, rooms: dict, room: dict) -> int:
    """Join a room to what the matter records next to it (unexplored rooms
    where the map has none yet), at most EXITS_FILLED; how many exits that
    added. What didn't fit is counted, per cell, in room["more"]. A
    document's room also gets its dates."""
    n = _take(ctx, rooms, room, neighbours(ctx, room, rooms), EXITS_FILLED)
    if room["kind"] == "doc":
        room["dates"] = doc_dates(ctx, room["ref"]) + [d for d in room.get("dates") or [] if d.get("by") != "matter"]
    room["explored"] = True
    return n


DATED = ("doc", "issue")        # rooms with a timeline: not people, whose dates are their documents'


@_locked
def add_date(m: Matter, name: str, room: str, when: str, what: str, until: str | None = None,
             by: str = "claude") -> dict:
    """A date Claude found for a room (an issue's, or one a document implies)."""
    from datetime import date as _d
    header, rooms = load(m, name)
    r = find(rooms, room)
    if r is None:
        raise ExploreError(f"no room {room!r} in map {name}")
    if r["kind"] not in DATED:
        raise ExploreError(f"a {r['kind']} room has no timeline: dates go on documents and issues")
    for x in (when, until):
        if x is not None:
            try:
                _d.fromisoformat(x)
            except ValueError:
                raise ExploreError(f"not a date: {x!r} (YYYY-MM-DD)")
    r.setdefault("dates", [])
    r["dates"] = [d for d in r["dates"] if not (d["date"] == when and d.get("by") == by)]
    r["dates"].append({"date": when, **({"until": until} if until else {}), "what": what, "by": by})
    save(m, name, header, rooms)
    return {"room": r["room"], "date": when, "dates": len(r["dates"])}


CELLS = {"people": "left", "documents": "right", "topics": "top", "questions": "bottom", "dates": "dates"}


@_locked
def more(m: Matter, name: str, room: str, cell: str, limit: int = 12, by: str = "claude") -> dict:
    """The next of one cell's rooms from the matter (what the user's "…" in
    that cell asks for); a room not explored yet is explored."""
    header, rooms = load(m, name)
    r = find(rooms, room)
    if r is None:
        raise ExploreError(f"no room {room!r} in map {name}")
    side = CELLS.get(cell.lower(), cell.lower())
    if side == "dates":
        if r["kind"] == "doc" and not r["explored"]:
            ctx = Ctx(m, by)
            before = set(rooms)
            added = fill(ctx, rooms, r)
            save(m, name, header, rooms)
            return {"room": r["room"], "cell": "dates", "exits_added": added, "dates": len(r.get("dates") or []),
                    "new_rooms": sorted(set(rooms) - before)}
        return {"room": r["room"], "cell": "dates", "exits_added": 0, "dates": len(r.get("dates") or []),
                "note": "the matter dates only documents: find this room's dates yourself (its documents, "
                        "events, analyze around) and add each with view explore date NAME ROOM YYYY-MM-DD --note"}
    if side not in SIDE_MAX:
        raise ExploreError(f"no cell {cell!r}: one of {', '.join(CELLS)}")
    ctx = Ctx(m, by)
    before = set(rooms)
    if not r["explored"]:
        added = fill(ctx, rooms, r)
    else:
        cands = [c for c in neighbours(ctx, r, rooms) if _cell_of(c[0]) == side]
        others = dict(r.get("more") or {})
        added = _take(ctx, rooms, r, cands, limit)
        r["more"] = {**{k: v for k, v in others.items() if k != side}, **r["more"]}
    save(m, name, header, rooms)
    left = (r.get("more") or {}).get(side, 0)
    return {"room": r["room"], "cell": cell, "exits_added": added, "new_rooms": sorted(set(rooms) - before),
            "left_in_matter": left,
            **({} if added or side == "bottom" else
               {"note": f"the matter records no more {cell} next to this room: find them yourself "
                        "(a search, a read) and add them with view explore add --from"})}


@_locked
def new(m: Matter, name: str, anchors: list[str], title: str | None = None, note: str | None = None,
        notes: dict | None = None, by: str = "claude", graph: bool = True, replace: bool = False) -> tuple[dict, dict]:
    if path_of(m, name).exists() and not replace:
        raise ExploreError(f"map {name!r} exists: add to it (view explore add), or pass --replace")
    ctx = Ctx(m, by)
    header = {"map": name, "title": title or name, "created": _now(), "by": by}
    rooms = {"lobby": {"room": "lobby", "kind": "lobby", "ref": "lobby", "title": title or "Where to start",
                       "sub": "", "note": note, "by": by, "explored": True, "exits": [], "added": _now()}}
    for a in anchors:
        r = room_for(ctx, rooms, a)
        _join(rooms["lobby"], r, None, by)
        if notes and notes.get(a):
            r["note"] = notes[a]
        if graph:
            fill(ctx, rooms, r)
    save(m, name, header, rooms)
    return header, rooms


@_locked
def add(m: Matter, name: str, ref: str, frm: str | None = None, rel: str | None = None, title: str | None = None,
        note: str | None = None, by: str = "claude", graph: bool = True) -> dict:
    """Add a room (or describe and explore one the map has), joined to ``frm``.
    Returns what changed."""
    header, rooms = load(m, name)
    ctx = Ctx(m, by)
    before = set(rooms)
    r = room_for(ctx, rooms, ref, title)
    if title:
        r["title"] = title
    if note is not None:
        r["note"], r["by"] = note, by
    if frm:
        f = find(rooms, frm)
        if f is None:
            raise ExploreError(f"no room {frm!r} in map {name}")
        _join(f, r, rel, by)
    filled = fill(ctx, rooms, r) if graph and not r["explored"] else 0
    if not graph and r["kind"] == "question":
        r["explored"] = True
    save(m, name, header, rooms)
    return {"room": r["room"], "title": r["title"], "explored": r["explored"], "exits_added": filled,
            "new_rooms": sorted(set(rooms) - before)}


@_locked
def join(m: Matter, name: str, a: str, b: str, rel: str | None = None, by: str = "claude") -> dict:
    header, rooms = load(m, name)
    ra, rb = find(rooms, a), find(rooms, b)
    if not ra or not rb:
        raise ExploreError(f"no room {a if not ra else b!r} in map {name}")
    _join(ra, rb, rel, by)
    save(m, name, header, rooms)
    return {"from": ra["room"], "to": rb["room"], "rel": rel}


# -- reading it --------------------------------------------------------------------------------

# a relation read from the other end: what the person "sent" is, from the email's room, "from" them
INVERSE = {"sent": "from", "from": "sent", "received": "to", "to": "received", "cc": "cc'd", "reply": "replied to",
           "replied to": "reply", "attachment": "attached to", "attached to": "attachment", "quoted": "quotes it",
           "quotes it": "quoted", "found": "found by", "evidence": "rests on it", "rests on this": "evidence",
           "filed under": "filed here", "filed here": "filed under", "email address": "is", "is": "email address",
           "names them": "named", "named": "names them", "bears on it": "bears on", "bears on": "bears on it",
           "mention them": "mentioned", "mentioned": "mention them", "in it": "in", "in": "in it",
           "about": "about it", "about it": "about", "near it": "near", "near": "near it"}


def inverse(rel: str | None) -> str | None:
    if rel is None:
        return None
    if rel.startswith("names it"):
        return rel.replace("names it", "named", 1)
    if rel.startswith("named ×"):
        return rel.replace("named", "names it", 1)
    if rel.endswith(" (them)"):
        return rel[:-7]
    return INVERSE.get(rel, rel)


def adjacency(rooms: dict) -> dict[str, list[tuple[str, str | None, bool]]]:
    """Each room's exits both ways: (other room, relation as read from this
    room, whether it is the other room's exit to this one)."""
    adj: dict[str, list] = {r: [] for r in rooms}
    for r in rooms.values():
        for x in r["exits"]:
            if x["to"] in rooms:
                adj[r["room"]].append((x["to"], x.get("rel"), False))
                adj[x["to"]].append((r["room"], inverse(x.get("rel")) if _read_both_ways(x.get("by")) else x.get("rel"), True))
    return adj


def _read_both_ways(by) -> bool:
    """An exit the matter or a worker made has a relation that reads the
    other way from the other end; Claude's say what Claude wrote."""
    return by == "matter" or str(by or "").startswith("worker:")


# -- work done by the viewer's workers (worker.py) --------------------------------------------------

# Each task: the rooms it is for, the relation it joins what it finds by (read from the room), and how
# to say what it looks for: of the room ("them", "it"), and of the room by name ({t}), one and many.
# Every task fills the room's Documents cell, where its "…" is.
TASKS = {
    "mentions": {"kinds": ("person", "entity"), "rel": "names them",
                 "short": ("document that mentions them", "documents that mention them"),
                 "long": ("document that mentions {t}", "documents that mention {t}")},
    "related": {"kinds": ("doc",), "rel": "same events",
                "short": ("document about the same events", "documents about the same events"),
                "long": ("document about the same events as “{t}”", "documents about the same events as “{t}”")},
    "bears": {"kinds": ("question", "issue"), "rel": "bears on it",
              "short": ("document that bears on it", "documents that bear on it"),
              "long": ("document that bears on “{t}”", "documents that bear on “{t}”")},
    # started from a date on the room's timeline, not its Documents "…"; {t} is the day ("Feb 24, 2026")
    "near": {"kinds": DATED, "rel": "near it", "from": "dates",
             "short": ("document near the date", "documents near the date"),
             "long": ("document near {t}", "documents near {t}")},
}
WORK = {t: x["short"][1] for t, x in TASKS.items()}


def work_key(task: str, date: str | None = None) -> str:
    """Where a room keeps a job's record: its task, or for a date's job (task "near") the task and the
    day, "near:2026-02-24", so several days of one timeline can be looked at at once (#136)."""
    return f"{task}:{date}" if date else task


def work_task(key: str) -> str:
    """The task of a record's key (work_key)."""
    return key.split(":", 1)[0]
WORK_KINDS = {t: x["kinds"] for t, x in TASKS.items()}


def work_words(task: str, title: str, n: int | None = None) -> str:
    """What ``task`` looks for, in a room called ``title``: "documents that mention Dana Okafor"."""
    one, many = TASKS[task]["long"]
    t = title if len(title) <= 48 else title[:47].rstrip() + "…"
    return (one if n == 1 else many).format(t=t)


def work_of(r: dict, task: str) -> dict | None:
    return (r.get("work") or {}).get(task)


def can_work(r: dict, task: str) -> bool:
    """Whether a worker could do ``task`` in this room: any time one isn't at it. Once one is done it
    can look again (the matter may have more documents now: #109), and finds only what's new, since
    what it found before is on the map, and searches leave that out."""
    w = work_of(r, task)
    return r["kind"] in WORK_KINDS[task] and (not w or w.get("state") != "running" or _stale(w))


def worked(r: dict, task: str) -> str | None:
    """The day a worker last finished ``task`` here, if one has."""
    w = work_of(r, task) or {}
    return (w.get("at") or "")[:10] or None if w.get("state") in ("done", "stopped") else None


def _stale(w: dict) -> bool:
    """A job that says it's running but started long ago died without saying so (its viewer closed)."""
    if w.get("state") != "running" or not w.get("since"):
        return False
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(w["since"])).total_seconds() > 600
    except ValueError:
        return True


@_locked
def set_work(m: Matter, name: str, room: str, task: str, **fields) -> dict:
    header, rooms = load(m, name)
    r = find(rooms, room)
    if r is None:
        raise ExploreError(f"no room {room!r} in map {name}")
    w = r.setdefault("work", {}).setdefault(task, {})
    w.update(fields)
    save(m, name, header, rooms)
    return w


# -- clusters: what a worker found next to a room, grouped by what it bears on ----------------------
#
# A worker looking for the documents that mention a person files each one under a cluster: one for
# each focus room (an issue, question, search or list next to the person, or else the map's subject)
# and one "other", for the person's broader role. A cluster is a room ("Dana Okafor · The missing
# pallet"), joined to the person, to its focus and to its documents; the person's room draws its
# clusters as groups in its Documents cell (shell.js: layoutRoom), and a cluster's own room is where
# to go for all of it, or to ask Claude to split it.

FOCUS_KINDS = ("issue", "question", "search", "list")


def focus_rooms(rooms: dict, room: dict, most: int = 3) -> list[dict]:
    """What a room's documents could be clustered by: the issues, questions, searches and lists next
    to it on the map; with none, the map's subject (its lobby)."""
    adj = adjacency(rooms)[room["room"]]
    out = [rooms[o] for o, _, _ in adj if rooms[o]["kind"] in FOCUS_KINDS]
    if not out and "lobby" in rooms:
        out = [rooms["lobby"]]
    return list({r["room"]: r for r in out}.values())[:most]


def clusters_of(rooms: dict, room: dict) -> list[dict]:
    """A room's clusters: a person's, then those for each date (in order), focus ones in the order
    made, "other" last."""
    xs = [rooms[x["to"]] for x in room["exits"] if x["to"] in rooms and rooms[x["to"]]["kind"] == "cluster"
          and rooms[x["to"]].get("of") == room["room"]]
    return sorted(xs, key=lambda c: (c.get("when") or "", c.get("focus") is None))


def cluster_docs(rooms: dict, c: dict) -> list[str]:
    return [x["to"] for x in c["exits"] if x["to"] in rooms and rooms[x["to"]]["kind"] == "doc"]


def cluster_room(rooms: dict, owner: dict, focus: dict | None, by: str, when: str | None = None) -> dict:
    """The cluster of ``owner``'s documents that bear on ``focus`` (None: the others), made if the map
    hasn't it, and joined to its owner and its focus. ``when``: a date's cluster (the documents near
    a day on the owner's timeline), not a person's; its focus may be the owner itself."""
    key = focus["room"] if focus else "other"
    rid = f"c-{owner['room']}-{when + '-' if when else ''}{key}"
    if rid not in rooms:
        if when:
            day = day_words(when)
            about = "other" if not focus else "this" if focus is owner else focus["title"]
            title = f"{owner['title']} · near {day} · {about}"
            note = (f"Documents dated near {day}, or that mention a day near it, about other things"
                    if not focus else f"Documents dated near {day}, or that mention a day near it, that bear on "
                    + ("it" if focus is owner else focus["title"]))
        else:
            title = f"{owner['title']} · {focus['title'] if focus else 'other'}"
            note = (f"Documents that mention {owner['title']} and bear on {focus['title']}" if focus else
                    f"Documents that mention {owner['title']}, about other things: who they are, "
                    "what else they do. Ask your agent to explore this to split it by topic")
        rooms[rid] = {"room": rid, "kind": "cluster", "ref": f"cluster:{owner['room']}/{when + '/' if when else ''}{key}",
                      "title": title, "sub": "", "of": owner["room"], "focus": focus["room"] if focus else None,
                      **({"when": when} if when else {}), "explored": True, "exits": [], "by": by, "note": note}
        _join(owner, rooms[rid], "near it" if when else "mention them", by)
        if focus and focus["kind"] != "lobby" and focus is not owner:   # the lobby isn't cluttered with every cluster
            _join(rooms[rid], focus, "about", by)
    return rooms[rid]


def day_words(when: str, until: str | None = None) -> str:
    """"Feb 24, 2026", or "Feb 24 – Mar 3, 2026"."""
    from datetime import date as _d
    try:
        a = _d.fromisoformat(when[:10])
    except ValueError:
        return when
    one = f"{a:%b} {a.day}, {a.year}"
    if not until or until[:10] == when[:10]:
        return one
    try:
        b = _d.fromisoformat(until[:10])
    except ValueError:
        return one
    return (f"{a:%b} {a.day} – {b:%b} {b.day}, {b.year}" if a.year == b.year
            else f"{one} – {b:%b} {b.day}, {b.year}")


def summary(header: dict, rooms: dict, here: dict | None = None) -> dict:
    out = {"map": header["map"], "title": header.get("title"), "rooms": len(rooms),
           "explored": sum(1 for r in rooms.values() if r["explored"]),
           "described": sum(1 for r in rooms.values() if r.get("note"))}
    work = [{"room": r["room"], "title": r["title"], "task": work_task(t),
             "what": (TASKS["near"]["long"][1].format(t=day_words(w["date"], w.get("until"))) if w.get("date")
                      else WORK.get(work_task(t), t)),
             **{k: w[k] for k in ("state", "found", "summary", "searched", "at") if k in w}}
            for r in rooms.values() for t, w in (r.get("work") or {}).items()]
    if work:
        out["work"] = work
        out["work_note"] = ("the viewer's workers (Claude Haiku, started by the user) did these; their rooms are "
                            "marked by worker:haiku. Don't redo one that is done or running")
    if here:
        adj = adjacency(rooms)
        rid = here.get("room")
        if rid in rooms:
            r = rooms[rid]
            out["here"] = {**{k: r.get(k) for k in ("room", "kind", "ref", "title", "sub", "note", "explored")},
                           "exits": [{"room": o, "title": rooms[o]["title"], "kind": rooms[o]["kind"], "rel": rel,
                                      "explored": rooms[o]["explored"]} for o, rel, _ in adj[rid]]}
        out["path"] = [{"room": p, "title": rooms[p]["title"]} for p in here.get("path", []) if p in rooms]
        if here.get("date") and rid in rooms:
            d = here["date"]
            out["this"] = {"date": d.get("date"), "what": d.get("what"), "room": rid, "title": rooms[rid]["title"],
                           **({"loc": d["loc"]} if d.get("loc") else {}),
                           "how": f"analyze around {d.get('date')}: what the matter has near it"}
        # the user selected a cell's "…": "this" is more of that cell, next to the room
        if here.get("more") and rid in rooms:
            side = CELLS.get(here["more"], "right")
            left = (rooms[rid].get("more") or {}).get(side) if side != "dates" else None
            out["this"] = {"more": here["more"], "room": rid, "title": rooms[rid]["title"],
                           "in_matter": left if rooms[rid]["explored"] else "not explored yet",
                           "how": f"view explore more {header['map']} {rid} {here['more']}"
                                  + ("" if side != "bottom" else
                                     f"; or think of some: view explore add {header['map']} question:… --from {rid}")
                                  + ("" if side != "dates" else
                                     f"; or find them: view explore date {header['map']} {rid} YYYY-MM-DD --note …")}
    return out


# -- showing it --------------------------------------------------------------------------------

# A room is drawn as a small graph on a grid of cells: the room in the middle,
# people to its left, documents to its right, topics and searches above,
# questions below, each cell labelled, so the place says what a node is and its
# words can be few. Each node is joined to the room and to nothing else, by
# right-angled edges: out of the room to a trunk, along it, and into the node,
# with the relation a tag on the node's border. A cell with more nodes than
# fit ends in a "+N more" node that opens the whole cell; a cell that could
# hold more than the map has (the room isn't explored, or the matter had more
# than were taken) ends in a "…" node the user can select, to ask for them.
SIDE = {"person": "left", "entity": "left", "doc": "right", "search": "top", "list": "top", "issue": "top",
        "lobby": "top", "question": "bottom", "cluster": "top"}
GROUP_MAX = 8                   # a cluster's documents written into its owner's room (the viewer shows 2,
                                # or 6 once its pile is opened, then the pile); all of them in its own room
SIDE_MAX = {"left": 4, "right": 4, "top": 2, "bottom": 2}      # nodes drawn in a cell drawn there (shell.js too)
CELL = {"left": "People", "right": "Documents", "top": "Topics", "bottom": "Questions"}
H = 42                          # a node's height (the layout itself is the viewer's: shell.js, layoutRoom)
WA = 56                         # a "…" node: more of the cell, to ask Claude for
# the cells a room not explored yet could fill from the matter (where its "…" go)
UNEXPLORED = {"person": ("left", "right"), "entity": ("left", "right", "top"), "doc": ("left", "right", "top", "dates"),
              "issue": ("left",), "search": ("right",), "list": ("right",)}
TL_H, TL_W = 70, 520            # the dates cell: a little timeline under the graph
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _date(r: dict) -> str:
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", r.get("sub") or "")
    return f"{MONTHS[int(m.group(2)) - 1]} {int(m.group(3))}, {m.group(1)}" if m else ""


REPLY = re.compile(r"^\s*((?:re|aw|sv)\s*:\s*)+", re.I)
FORWARD = re.compile(r"^\s*((?:fwd?|wg)\s*:\s*)+", re.I)


def _label(r: dict) -> str:
    """A node's title, without the RE:/FW: that would take its little room
    (the edge says "reply")."""
    t = r["title"]
    return FORWARD.sub("", REPLY.sub("", t)) if r["kind"] == "doc" else t


def _short(r: dict, rel: str | None = None) -> str:
    """The one line under a node's title: what is needed to choose it."""
    if r["kind"] == "doc":
        return _date(r) or (r.get("sub") or "").split(" · ")[0]
    if r["kind"] == "cluster":
        return r.get("sub") or ""
    if r["kind"] == "person":
        return (r.get("sub") or "").split(" · ")[0] if "@" in (r.get("sub") or "") and r["title"] != r["ref"][7:] else ""
    return ""


def _weight(rel: str | None) -> float:
    m = re.search(r"×(\d+)", rel or "")
    return round(min(1.8 + int(m.group(1)) / 4, 4.5), 1) if m else 1.8


def _span(d: dict):
    """The days a dated entry covers: (first, last)."""
    import calendar
    from datetime import date as _d
    s, u = d["date"], d.get("until") or d["date"]
    try:
        a = _d.fromisoformat(s) if len(s) == 10 else _d(int(s[:4]), int(s[5:7]), 1)
        if len(u) == 10:
            b = _d.fromisoformat(u)
        else:
            b = _d(int(u[:4]), int(u[5:7]), calendar.monthrange(int(u[:4]), int(u[5:7]))[1])
    except ValueError:
        return None
    return a, max(a, b)


def _day_label(d, year=False) -> str:
    return f"{MONTHS[d.month - 1]} {d.day}" + (f", {d.year}" if year else "")


GAP_MIN, PIECES, BRK = 14, 4, 22    # a break: a gap of at least 2 weeks, much wider than usual; pieces at most; its px


def _pieces(days: list) -> list[list]:
    """Sorted distinct days cut into runs at gaps much wider than the usual
    spacing (at least GAP_MIN days, four times the median), at most PIECES
    runs: the widest gaps are the cuts."""
    gaps = sorted(((days[i + 1] - days[i]).days, i) for i in range(len(days) - 1))
    if not gaps:
        return [days]
    usual = sorted(g for g, _ in gaps)[len(gaps) // 2] or 1
    cuts = sorted(i for g, i in sorted(gaps, reverse=True)[:PIECES - 1] if g >= GAP_MIN and g > 4 * usual)
    out, start = [], 0
    for i in cuts:
        out.append(days[start:i + 1])
        start = i + 1
    out.append(days[start:])
    return out


def _scale(days: list, L: float, R: float):
    """A piecewise scale: each run of dates (between breaks) gets width for
    how many days it has, and its own days-to-px. Returns X(day), the
    pieces as (first, last, x0, x1), and the breaks as (x, days skipped)."""
    pieces = _pieces(days)
    room = R - L - BRK * (len(pieces) - 1)
    weights = [len(p) + 1 for p in pieces]
    spans, x = [], L
    for p, wt in zip(pieces, weights):
        w = room * wt / sum(weights)
        spans.append((p[0], p[-1], x, x + w))
        x += w + BRK
    breaks = [(spans[i][3] + BRK / 2, (spans[i + 1][0] - spans[i][1]).days) for i in range(len(spans) - 1)]

    def X(d):
        for a, b, x0, x1 in spans:
            if d <= b or (a, b, x0, x1) == spans[-1]:
                if d < a:               # between pieces: at the break before this one
                    return round(x0 - BRK / 2)
                if a == b:
                    return round((x0 + x1) / 2)
                return round(x0 + (d - a).days / (b - a).days * (x1 - x0))
        return round(R)
    return X, spans, breaks


def _gap(days: int) -> str:
    return f"{days // 365} yr" if days >= 730 else f"{days // 30} mo" if days >= 60 else f"{days // 7} wk"


def _timeline(r: dict, w: int, ask: bool) -> str:
    """The dates cell: the room's dates on a little timeline, not nodes. A
    tick for a day (taller for several), a bar for a range or a month; the
    document's own date marked. Click one for its words in the document,
    and to make it "this"."""
    pts = [(d, sp) for d in r.get("dates") or [] if (sp := _span(d))]
    # a date can be handed to a worker: the documents near it (worker.py, task "near")
    wk = ' data-worker="near"' if r["kind"] in TASKS["near"]["kinds"] else ""
    out = [f'<div class="gtl" style="width:{w}px;height:{TL_H}px">',
           '<span class="gcell" style="left:0;top:0">Dates</span>']
    right = w - (WA + 12 if ask else 0)
    if pts:
        lo, hi = min(sp[0] for _, sp in pts), max(sp[1] for _, sp in pts)
        L, R = 14, right - 14
        X, spans, breaks = _scale(sorted({x for _, sp in pts for x in sp}), L, R)
        ay = 34
        # the axis, one stretch per piece, with a break between pieces saying how much was left out
        for a, b, p0, p1 in spans:
            out.append(f'<div class="gtl-axis" style="left:{round(p0) - 6}px;width:{round(p1 - p0) + 12}px;top:{ay}px"></div>')
        for bx, skipped in breaks:
            out.append(f'<span class="gtl-brk" style="left:{round(bx)}px;top:{ay - 7}px" '
                       f'title="{skipped} days with nothing">⫽</span>'
                       f'<span class="gtl-gap" style="left:{round(bx)}px;top:{ay - 21}px">{_gap(skipped)}</span>')
        days: dict = {}
        for d, (a, b) in pts:
            if a == b and len(d["date"]) == 10:
                days.setdefault(a, []).append(d)
            else:
                tip = f"{_day_label(a, True)} – {_day_label(b, True)} · {d['what']}"
                out.append(f'<a class="gspan{" claude" if d.get("by") != "matter" else ""}" href="#date"{wk} '
                           f'data-date="{d["date"]}" data-from="{a.isoformat()}" data-until="{b.isoformat()}" data-what="{html.escape(d["what"])}" data-loc="{html.escape(d.get("loc") or "")}" '
                           f'title="{html.escape(tip)}" style="left:{X(a)}px;width:{max(X(b) - X(a), 4)}px;top:{ay - 3}px"></a>')
        for a, ds in sorted(days.items()):
            own = any(d.get("own") for d in ds)
            mine = any(d.get("by") != "matter" for d in ds)
            first = next((d for d in ds if d.get("loc")), ds[0])
            words = [("this document's date (" + d["what"] + ")") if d.get("own") else
                     (f"“{d['what']}”" if d.get("by") == "matter" else d["what"] + " — your agent") for d in ds]
            tip = _day_label(a, True) + " · " + "; ".join(words)
            h = min(10 + 4 * (len(ds) - 1), 22) + (6 if own else 0)
            out.append(f'<a class="gtick{" own" if own else ""}{" claude" if mine else ""}" href="#date"{wk} '
                       f'data-date="{a.isoformat()}" data-from="{a.isoformat()}" data-until="{a.isoformat()}" data-what="{html.escape(words[0])}" '
                       f'data-loc="{html.escape(first.get("loc") or "")}" title="{html.escape(tip)}" '
                       f'style="left:{X(a)}px;top:{ay - h}px;height:{h}px"></a>')
        # few words: the document's own date, each piece's ends (a break makes them needed), the gaps' lengths
        own = next((sp[0] for d, sp in pts if d.get("own")), None)
        placed = []
        ends = [x for a, b, _, _ in spans for x in (a, b)]
        # a year on the first label of the timeline, and wherever a piece starts in a new year
        yeared = {spans[0][0]} | {spans[i][0] for i in range(1, len(spans)) if spans[i][0].year != spans[i - 1][1].year}
        if own is not None and own.year != spans[0][0].year:
            yeared.add(own)
        for d, cls in [(own, " own")] + [(x, "") for x in ends]:
            if d is None:
                continue
            text = _day_label(d, year=d in yeared)
            half = 2.9 * len(text)                  # about half its width at 10px
            if any(abs(X(d) - p) < half + ph + 6 for p, ph in placed):
                continue
            placed.append((X(d), half))
            out.append(f'<span class="gtl-l{cls}" style="left:{X(d)}px;top:{ay + 6}px">{text}</span>')
    if ask:
        out.append(f'<a class="gn gask" href="#more-dates" data-more="dates" '
                   f'title="{"Dates not looked for yet" if not r["explored"] else "No dates yet"}: select this, then ask your agent about it" '
                   f'style="left:{right + 12}px;top:{20}px;width:{WA}px;height:{H - 6}px"><span class="gt">…</span></a>')
    out.append("</div>")
    return "".join(out)


def _node(rooms, o, rel, cell, extra_short="", extra_cls="", group=None) -> str:
    """A neighbour's node: what it is, and its relation to the room. Where it
    goes is the viewer's (it lays the room out for the way the user came)."""
    r = rooms[o]
    tip = " · ".join(e for e in (rel, r["title"], r.get("sub"), "not explored yet" if not r["explored"] else "") if e)
    short = " · ".join(e for e in (_short(r, rel), extra_short) if e)
    cls = f'gn k-{r["kind"]}' + ("" if r["explored"] else " unexplored") + extra_cls
    inner = (f'<span class="gt">{html.escape(_label(r))}</span>'
             + (f'<span class="gs">{html.escape(short)}</span>' if short else ""))
    return (f'<a class="{cls}" href="#room-{r["room"]}" data-cell="{cell}"'
            + (f' data-group="{html.escape(group)}"' if group else "")
            + (f' data-rel="{html.escape(rel)}"' if rel else "")
            + f' data-weight="{_weight(rel)}" title="{html.escape(tip)}">{inner}</a>')


def _graph(rooms, adj, rid, exits):
    """A room as a small graph: the room, and its neighbours by cell (people,
    documents, topics, questions), each with its relation; a "…" for a cell
    that could hold more than the map has; the dates as a timeline. The
    viewer lays it out: the cells' usual places are people left, documents
    right, topics above and questions below, turned or mirrored so the room
    the user came from is on the side they came from; it draws as many of a
    cell as fit there, then "+N more", and the right-angled edges."""
    r = rooms[rid]
    sides: dict[str, list] = {k: [] for k in SIDE_MAX}
    for e in exits:
        sides[SIDE.get(rooms[e[0]]["kind"], "top")].append(e)
    # the room's own clusters are drawn as groups in its Documents cell, not as topics
    owned = clusters_of(rooms, r)
    mine = {c["room"] for c in owned}
    sides["top"] = [e for e in sides["top"] if e[0] not in mine]
    for xs in sides.values():
        # explored and described first, then what the matter suggested (already ranked)
        xs.sort(key=lambda e: (not rooms[e[0]]["explored"], not rooms[e[0]].get("note")))
    # two nodes that would read the same (copies of one email in two mailboxes): say whose
    seen: dict = {}
    for xs in sides.values():
        for o, rel, _ in xs:
            seen.setdefault((_label(rooms[o]), _short(rooms[o])), []).append(o)
    whose = {o: (rooms[o].get("sub") or "").split(" · ")[-1] for os_ in seen.values() if len(os_) > 1 for o in os_}
    # "…": what the map doesn't have yet. None: not looked for (the room isn't explored); N: the matter has N more
    asks: dict[str, int | None] = ({k: None for k in UNEXPLORED.get(r["kind"], ())} if not r["explored"]
                                   else {k: v for k, v in (r.get("more") or {}).items() if v and (k in SIDE_MAX)})
    # a worker could look for more here, or is looking (its "…" is where the viewer shows it working)
    work_ask = next((t for t in WORK if TASKS[t].get("from") != "dates"
                     and (can_work(r, t) or (work_of(r, t) or {}).get("state") == "running")), None)
    if work_ask:
        asks.setdefault("right", None)
    ask_dates = "dates" in asks or (r["kind"] == "issue" and not r.get("dates"))
    asks.pop("dates", None)
    parts = ['<svg class="gedges"></svg>']
    for side, xs in sides.items():
        cell = CELL[side].lower()
        if side == "right" and owned:
            parts += _groups(rooms, r, xs, owned, whose)
            continue
        parts += [_node(rooms, o, rel, cell, whose.get(o, "")) for o, rel, _ in xs]
    for side, v in asks.items():
        name = CELL[side].lower()
        tip = f"{CELL[side]} not looked for yet" if v is None else f"{v} more {name} in the matter"
        worker = work_ask if work_ask and side == "right" else None
        looked = worker and worked(r, worker)
        if worker:
            tip = ("more documents in the matter, and " if v else "") + (
                f"an agent looked for {WORK[worker]} on {looked}; it can look again, for what's new"
                if looked else f"{WORK[worker]} not looked for yet")
        parts.append(f'<a class="gn gask" href="#more-{name}" data-cell="{name}" data-more="{name}" '
                     + (f'data-worker="{worker}" data-work-what="{html.escape(work_words(worker, r["title"]))}" '
                        f'data-work-one="{html.escape(work_words(worker, r["title"], 1))}" ' if worker else "")
                     + (f'data-worked="{looked}" ' if looked else "")
                     + f'title="{html.escape(tip)}: select this, then ask your agent about it'
                     + (", or double-click to let an agent look" if worker else "") + '"><span class="gt">…</span></a>')
    if r["kind"] in DATED and (r.get("dates") or ask_dates):
        parts.append(_timeline(r, TL_W, ask_dates))
    kind = {"lobby": "map", "doc": "document", "cluster": "documents"}.get(r["kind"], r["kind"])
    note = r.get("note") or ""
    who = "" if not note else (" — your agent" if r.get("by", "claude") == "claude" else " — " + _author(r["by"]))
    inner = (f'<span class="gk">{kind}</span><span class="gt">{html.escape(r["title"])}</span>'
             + (f'<span class="gs">{html.escape(r["sub"])}</span>' if r.get("sub") else "")
             + (f'<span class="gnote">{html.escape(note)}<i>{html.escape(who)}</i></span>' if note else
                '<span class="gnote gnone">not explored yet</span>' if not r["explored"] else ""))
    tip = "Click to read it all" + (", and to show the document again" if r["kind"] == "doc" else "")
    parts.append(f'<div class="gn gc k-{r["kind"]}" tabindex="0" title="{tip}">{inner}</div>')
    # .gin holds the drawing so the viewer can shift it, when it places the user's earlier rooms around it
    return f'<div class="gwrap"><div class="gin">{"".join(parts)}</div></div>', sides


def _groups(rooms, r, direct, owned, whose) -> list[str]:
    """A Documents cell drawn as groups: the room's own documents, then each of its clusters, each
    under a heading. A heading leads to the whole group: a cluster's room, or the cell's own list
    (the "+N more" view, when the cell has one)."""
    out = []

    def head(gid, text, n, href):
        what = f'{html.escape(text)} <span>{n}</span>'
        attrs = f'class="ghead" data-cell="documents" data-group="{gid}" data-total="{n}"'
        if not href:
            return f'<span {attrs}>{what}</span>'
        tip = f'{text}: all {n} {"document" if n == 1 else "documents"}'
        return f'<a {attrs} href="{href}" title="{html.escape(tip)}">{what}</a>'
    if direct:
        grid = len(direct) > min(SIDE_MAX.values()) + 1
        own = "Sent and received" if all(rel in ("sent", "received") for _, rel, _ in direct) else "Next to them"
        out.append(head("here", own if r["kind"] in ("person", "entity") else "On the map", len(direct),
                        f'#room-{r["room"]}--documents' if grid else ""))
        out += [_node(rooms, o, rel, "documents", whose.get(o, ""), group="here") for o, rel, _ in direct]
    for c in owned:
        docs = cluster_docs(rooms, c)
        focus = rooms.get(c.get("focus") or "")
        about = ("This " + {"doc": "document"}.get(r["kind"], r["kind"]) if focus is r
                 else focus["title"] if focus else "Other")
        if c.get("when"):
            about = f"{day_words(c['when']).rsplit(',', 1)[0]} · {about}"
        out.append(head(c["room"], about, len(docs), f'#room-{c["room"]}'))
        out += [_node(rooms, d, None, "documents", group=c["room"]) for d in docs[:GROUP_MAX]]
    return out


def _author(by) -> str:
    by = str(by)
    if by.startswith("worker:"):
        return "an agent"           # Claude Haiku, but the user needn't know which model (#107)
    return by.removeprefix("user:")


def _work_line(r: dict) -> str:
    """What the room's workers did, for the foot of the room."""
    out = []
    for k, w in (r.get("work") or {}).items():
        n, t = w.get("found", 0), work_task(k)
        if t not in TASKS:
            continue
        what = (TASKS[t]["long"][n != 1].format(t=day_words(w["date"], w.get("until"))) if w.get("date")
                else TASKS[t]["short"][n != 1])
        if w.get("state") == "done":
            out.append(f"An agent found {n} {what}" + (f" ({w['at'][:10]})" if w.get("at") else ""))
        elif w.get("state") == "stopped":
            out.append(f"An agent was stopped looking for {what} ({n} found)")
    return " · ".join(out)


def _room_html(header, rooms, adj, rid) -> str:
    r = rooms[rid]
    nav = ('<nav class="ex-nav"><a href="#back" data-room-back title="back">◀</a>'
           '<span class="ex-path" data-room-path></span><span class="ex-newcount" data-room-new></span></nav>')
    exits = adj[rid]
    graph, sides = _graph(rooms, adj, rid, exits)
    # no button to copy a prompt: Claude's "this" is the room the user stands in (view explore state)
    hint = ("Not explored yet: ask your agent to explore this" if not r["explored"]
            else "Ask your agent about this to explore further")
    if _work_line(r):
        hint = _work_line(r) + " · " + hint
    attrs = " ".join(f'data-{k}="{html.escape(str(r[k]))}"' for k in ("kind", "ref", "title"))
    # its neighbours, for the viewer to find the user's earlier rooms two steps away
    near = " ".join(dict.fromkeys(o for o, _, _ in exits))
    out = [f'<section class="ex-room" data-room="{rid}" id="room-{rid}" {attrs} data-explored="{int(r["explored"])}" '
           f'data-adj="{near}">'
           f'{nav}{graph}<div class="ex-status">{hint}</div></section>']
    # what didn't fit in a cell: its own view, every node of the cell as a grid, reached from "+N more"
    # (a cell drawn above or below holds the fewest, so any cell with more than that gets one)
    for side, xs in sides.items():
        if len(xs) <= min(SIDE_MAX.values()) + 1:
            continue
        name = CELL[side].lower()
        cells = "".join(_node(rooms, o, rel, name, extra_cls=" gcell")
                        .replace("<span class=\"gt\">", f'<span class="gr">{html.escape(rel or "")}</span><span class="gt">', 1)
                        for o, rel, _ in xs)
        out.append(f'<section class="ex-room" data-room="{rid}--{name}" id="room-{rid}--{name}" data-of="{rid}" '
                   f'data-kind="{r["kind"]}" data-ref="{html.escape(r["ref"])}" '
                   f'data-title="{html.escape(r["title"])}: {CELL[side].lower()}" data-explored="{int(r["explored"])}">'
                   f'{nav}<h3 class="ex-gridhead">{CELL[side]} <span>{len(xs)}</span> · {html.escape(r["title"])}</h3>'
                   f'<div class="ggrid">{cells}</div></section>')
    return "".join(out)


def render(header: dict, rooms: dict) -> dict:
    """The pane's files: every room, one shown at a time by the viewer."""
    adj = adjacency(rooms)
    body = "".join(_room_html(header, rooms, adj, rid) for rid in rooms)
    doc = (f'<div class="ex" data-rooms data-map="{html.escape(header["map"])}" data-start="lobby">{body}</div>')
    return {"index.html": base64.b64encode(doc.encode()).decode()}
