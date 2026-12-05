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
import hashlib
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .matter import Matter

KINDS = ("lobby", "entity", "person", "doc", "issue", "search", "list", "question")
EXITS_FILLED = 24       # exits taken from the matter for one room; Claude can add more
EXITS_SHOWN = 5         # exits shown in full per group; the rest are folded
GROUPS = [("doc", "Documents"), ("person", "People"), ("entity", "People, firms and things"), ("issue", "Issues"),
          ("search", "Searches and lists"), ("list", "Searches and lists"), ("question", "Open questions"),
          ("lobby", "Back to the start")]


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
    """What the matter records next to a room, as (ref, relation), at most
    EXITS_FILLED: what touches the rooms already on the map first (an email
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
                out.append((g.other(e, ref), {"family": "attachment or parent", "reply": "reply",
                                              "quotes": "quotes or quoted"}.get(e["kind"], e["kind"])))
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
        for it in items[:15]:
            out.append(("doc:" + locators.parse(it["loc"])["doc"], "found"))
    elif kind == "list":
        from . import lists, locators
        _, items = lists.read(Path(m.workspace) / ref.removeprefix("list:"))
        for it in items[:15]:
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
    return uniq[:EXITS_FILLED]


# -- changing a map ---------------------------------------------------------------------------

def find(rooms: dict, key: str) -> dict | None:
    """A room by its ID, or by what it refers to."""
    if key in rooms:
        return rooms[key]
    k = key.strip()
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


def fill(ctx: Ctx, rooms: dict, room: dict) -> int:
    """Join a room to what the matter records next to it (unexplored rooms
    where the map has none yet); how many exits that added."""
    before = len(room["exits"])
    for ref, rel in neighbours(ctx, room, rooms):
        try:
            other = room_for(ctx, rooms, ref)
        except (ExploreError, KeyError):
            continue
        _join(room, other, rel, "matter")
    room["explored"] = True
    return len(room["exits"]) - before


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


def join(m: Matter, name: str, a: str, b: str, rel: str | None = None, by: str = "claude") -> dict:
    header, rooms = load(m, name)
    ra, rb = find(rooms, a), find(rooms, b)
    if not ra or not rb:
        raise ExploreError(f"no room {a if not ra else b!r} in map {name}")
    _join(ra, rb, rel, by)
    save(m, name, header, rooms)
    return {"from": ra["room"], "to": rb["room"], "rel": rel}


# -- reading it --------------------------------------------------------------------------------

def adjacency(rooms: dict) -> dict[str, list[tuple[str, str | None, bool]]]:
    """Each room's exits both ways: (other room, relation, whether it is the
    other room's exit to this one)."""
    adj: dict[str, list] = {r: [] for r in rooms}
    for r in rooms.values():
        for x in r["exits"]:
            if x["to"] in rooms:
                adj[r["room"]].append((x["to"], x.get("rel"), False))
                adj[x["to"]].append((r["room"], x.get("rel"), True))
    return adj


def summary(header: dict, rooms: dict, here: dict | None = None) -> dict:
    out = {"map": header["map"], "title": header.get("title"), "rooms": len(rooms),
           "explored": sum(1 for r in rooms.values() if r["explored"]),
           "described": sum(1 for r in rooms.values() if r.get("note"))}
    if here:
        adj = adjacency(rooms)
        rid = here.get("room")
        if rid in rooms:
            r = rooms[rid]
            out["here"] = {**{k: r.get(k) for k in ("room", "kind", "ref", "title", "sub", "note", "explored")},
                           "exits": [{"room": o, "title": rooms[o]["title"], "kind": rooms[o]["kind"], "rel": rel,
                                      "explored": rooms[o]["explored"]} for o, rel, _ in adj[rid]]}
        out["path"] = [{"room": p, "title": rooms[p]["title"]} for p in here.get("path", []) if p in rooms]
    return out


# -- showing it --------------------------------------------------------------------------------

def _group(rooms: dict, rid: str) -> str:
    k = rooms[rid]["kind"]
    return next((g for kk, g in GROUPS if kk == k), "Other")


def _exit_html(rooms, adj, here, o, rel, back) -> str:
    r = rooms[o]
    beyond = len([x for x in adj[o] if x[0] != here])
    tail = f'<span class="ex-beyond" title="{beyond} rooms beyond it">→ {beyond}</span>' if r["explored"] and beyond else ""
    rel_html = f'<span class="ex-rel">{html.escape(rel)}</span> ' if rel else ""
    loc = f' data-locator="{html.escape(r["ref"])}"' if r["kind"] == "doc" else ""
    cls = "" if r["explored"] else ' class="ex-unexplored" title="not explored yet"'
    sub = f' <span class="ex-sub">{html.escape(r["sub"])}</span>' if r.get("sub") else ""
    # one line each, however long: the details are cut off rather than wrapped
    return f'<li class="ex-exit"{loc}>{rel_html}<a href="#room-{r["room"]}"{cls}>{html.escape(r["title"])}</a> {tail}{sub}</li>'


def _room_html(header, rooms, adj, rid) -> str:
    r = rooms[rid]
    parts = [f'<nav class="ex-nav"><a href="#back" data-room-back>◀ back</a><a href="#room-lobby">start</a>'
             f'<span class="ex-path" data-room-path></span><span class="ex-newcount" data-room-new></span></nav>']
    kind = {"lobby": "map", "entity": "entity", "person": "person", "doc": "document", "issue": "issue",
            "search": "search", "list": "list", "question": "question"}[r["kind"]]
    parts.append(f'<header class="ex-head"><span class="ex-kind">{kind}</span><h2>{html.escape(r["title"])}</h2>'
                 + (f'<p class="ex-sub">{html.escape(r["sub"])}</p>' if r.get("sub") else "") + "</header>")
    if r["kind"] == "doc":
        parts.append(f'<p class="ex-open"><a href="loc:{html.escape(r["ref"])}">Open the document ▸</a></p>')
    if r.get("note"):
        who = "Claude" if r.get("by", "claude") == "claude" else str(r["by"]).removeprefix("user:")
        parts.append(f'<div class="ex-note">{html.escape(r["note"])}<span class="ex-by"> — {html.escape(who)}</span></div>')
    # the way to the lobby is the nav's "start", not an exit
    exits = [x for x in adj[rid] if x[0] != "lobby" or rid == "lobby"]
    if not r["explored"]:
        parts.append('<p class="ex-stub">Not explored yet: what is next to it hasn\'t been looked at. '
                     f'<button type="button" data-ask="Explore this: {html.escape(r["title"])}">Ask Claude to explore this</button></p>')
    groups: dict[str, list] = {}
    for o, rel, back in exits:
        groups.setdefault(_group(rooms, o), []).append((o, rel, back))
    order = [g for _, g in GROUPS] + ["Other"]
    for g in sorted(groups, key=lambda g: order.index(g) if g in order else 99):
        xs = groups[g]
        # explored rooms and Claude's own exits first, then what the matter suggested
        xs.sort(key=lambda x: (not rooms[x[0]]["explored"], not rooms[x[0]].get("note")))
        shown, folded = xs[:EXITS_SHOWN], xs[EXITS_SHOWN:]
        body = "".join(_exit_html(rooms, adj, rid, *x) for x in shown)
        more = (f'<details class="ex-more"><summary>{len(folded)} more</summary><ul>'
                + "".join(_exit_html(rooms, adj, rid, *x) for x in folded) + "</ul></details>") if folded else ""
        parts.append(f'<section class="ex-group"><h3>{html.escape(g)} <span class="ex-count">{len(xs)}</span></h3>'
                     f'<ul>{body}</ul>{more}</section>')
    if r["explored"] and not exits:
        parts.append('<p class="ex-stub">No exits recorded.</p>')
    if r["explored"] and r["kind"] != "lobby":
        parts.append(f'<p class="ex-ask"><button type="button" data-ask="Explore this further: {html.escape(r["title"])}">'
                     'Ask Claude to look further from here</button></p>')
    # the rest of the map: one folded line, so it never crowds the room
    near = {rid, *(o for o, _, _ in exits)}
    far = [x for x in rooms.values() if x["room"] not in near and x["explored"]]
    unexplored = sum(1 for x in rooms.values() if x["room"] not in near and not x["explored"])
    far = [x for x in far if x["room"] != "lobby"]
    if far or unexplored:
        links = " · ".join(f'<a href="#room-{x["room"]}">{html.escape(x["title"])}</a>' for x in far)
        what = [f"{len(far)} explored room{'s' * (len(far) != 1)}" if far else "",
                f"{unexplored} not explored yet" if unexplored else ""]
        parts.append(f'<details class="ex-elsewhere"><summary>Elsewhere on the map: {", ".join(x for x in what if x)}</summary>'
                     f'<p>{links or "Nothing else explored yet."}</p></details>')
    attrs = " ".join(f'data-{k}="{html.escape(str(r[k]))}"' for k in ("kind", "ref", "title"))
    return (f'<section class="ex-room" data-room="{rid}" id="room-{rid}" {attrs} data-explored="{int(r["explored"])}">'
            + "".join(parts) + "</section>")


def render(header: dict, rooms: dict) -> dict:
    """The pane's files: every room, one shown at a time by the viewer."""
    adj = adjacency(rooms)
    body = "".join(_room_html(header, rooms, adj, rid) for rid in rooms)
    doc = (f'<div class="ex" data-rooms data-map="{html.escape(header["map"])}" data-start="lobby">{body}</div>')
    return {"index.html": base64.b64encode(doc.encode()).decode()}
