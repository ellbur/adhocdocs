"""Workers: small, cheap agents the user starts by clicking on an explore map.

Claude Code is the matter's main agent, and the viewer can't prompt it
(docs/OPENCODE.md). But some of what "explore this" asks for is menial: a
search job, not judgment. A worker does one such job for one room of a map,
on the host, while the user carries on walking, and adds what it finds to
the map as it goes (docs/WORKERS.md).

The tasks (``TASKS``; explore.TASKS has where each is offered, and how it is
said), each filling the room's Documents cell:

- **mentions**: the documents that mention a person (a ``person`` room from
  the email headers, or an ``entity``). The room's own exits already have
  the emails the person sent and received; this looks for the documents
  that talk *about* them.
- **related**: the documents about the same events as a document (a
  ``doc`` room): the same order, shipment or incident, seen from another
  side, beyond the document's own thread, which the room has already.
- **bears**: the documents that bear on a question or an issue Claude put
  on the map (``question``, ``issue``).

How a worker is kept small and safe:

- **Model:** Claude Haiku, effort low, a handful of turns.
- **Tools:** its own, in this process: ``search`` (the matter's keyword
  search, with the hits only in email headers left out), ``read`` (the words
  around the hits in one document), ``found`` (a document, and how it
  bears on the room), ``done``. No shell, no files, no network but the API.
- **Privilege:** documents the privilege screen holds back are never shown
  to it, not even their snippets; they are only counted.
- **Context:** the room (a person's names and addresses, a document's
  text, a question), what the map is about (its title and the note on its
  start), the rooms the user walked through to get here, and the documents
  already joined to the room (left out of its results). Not the
  conversation with Claude.
- **Limits:** turns, searches, reads, finds and seconds, all small. A limit
  reached is said to the model in the tool result, and the job ends with
  what it found.
- **Not stepping on others:** every change to the map is made under the
  map's lock on a fresh copy (explore.lock), so Claude and other workers
  can change it at the same time. The room records the job (``work``), so
  the viewer starts one job per room and task, and Claude (``view explore
  state``) sees what's running or done.
- **Record:** each model request is summarized in the matter's audit log
  (tokens, cost), as the gateway does for sessions.

It prints its progress as JSON lines on stdout for the viewer, which shows
it on the map.

    adhoc worker TASK MAP ROOM [--path TITLE…]
"""

import json
import re
import signal
import sys
import time
from dataclasses import dataclass, field

from . import explore as ex
from . import keys, privscreen
from .usage import PRICES
from .matter import Matter

MODEL = "claude-haiku-5-5"
PRICE = PRICES[MODEL]           # $ per million tokens (usage.py)
BY = "worker:haiku"


@dataclass
class Limits:
    turns: int = 10
    searches: int = 8
    reads: int = 8
    finds: int = 12
    aside: int = 3               # found that don't bear on the map's subject
    per_focus: int = 12          # clustered: found for one focus
    other: int = 4               # clustered: found for none (the person's broader role)
    clustered_finds: int = 20    # clustered: found in all
    seconds: float = 180
    results: int = 15            # documents shown from one search
    read_chars: int = 2400       # characters shown from one document
    doc_chars: int = 3000        # related: the characters of the room's own document it is given


class Stopped(Exception):
    pass


def emit(**ev):
    print(json.dumps(ev, ensure_ascii=False), flush=True)


ALONE = """\
for a lawyer exploring the matter as a map. You run on your own: no one reads \
your messages, only what you record with `found`.
"""
SYNTAX = """Keyword syntax: "exact phrase", OR, AND, NOT, w/5 (within 5 words), \
trailing * for prefixes."""
# for the tasks whose searches can turn up more than they may record (related, bears)
CHOOSE = """\
The documents you may record are few: spend them on what the lawyer would \
most want to see, not on what a search listed first (results are newest \
first, not best first). Search from more than one side before you record: \
the documents that matter most often don't share the first words you try. \
`read` one when its snippets don't make clear what it says.
"""
DONE = """\
3. Call `done` when the searches stop turning up new documents, or a limit \
is reached, with what you found. Don't conclude from snippets you didn't \
read what the documents don't say. Don't search the same thing twice.
"""

SYSTEM = """\
You find documents in a legal matter that mention one person, """ + ALONE + """

What counts: a document that talks about the person or to them by name in \
its text: "ask Dana", "Ms. Okafor approved it", a signature block, a name on \
a receipt. What doesn't: being only in the From/To/Cc lines (the search \
already leaves those out), or a different person with the same name. When \
a snippet doesn't make clear which person it is, `read` the document.

How to work:
1. Search for the ways the documents could name them: full name, surname, \
first name with a word from their context, a title ("Ms. Okafor"), the \
part of their address before the @. """ + SYNTAX + """ One or two words \
alone match too much; combine them.
2. Record each document that mentions them with `found`, with how, in a \
few words a lawyer can scan ("asks Zoë to call her about the receipt"), \
and the cluster it goes in: the focus it bears on (f1, f2…: what the lawyer \
is looking into here, listed below), or `other`. A result's `about` says \
which focus it touches on the map already: take it unless the document says \
otherwise. Documents for a focus are what the lawyer wants first: record \
every one you find. `other` is for mentions that bear on none of them: they \
say who the person is and what else they do (a potluck list or a birthday \
note says little; a role, a title, who they work with says more): record \
the few that say most about their role. In `done`, name a cluster by \
what it is about, not f1.
3. Call `done` when the searches stop turning up new documents, or a limit \
is reached. Don't search the same thing twice.
"""

RELATED_SYSTEM = """\
You find documents in a legal matter about the same events as one document, """ + ALONE + """
What counts: another document about the same transaction, shipment, incident \
or exchange: one that cites the same order, invoice, tracking or claim \
numbers, or tells of the same event from another side (a log entry, a \
report, a later letter, a note made at the time). What doesn't: the \
document's own replies, forwards and attachments (they are on the map \
already), or a document that only shares a common word or a party's name.

How to work:
1. From the document's text, pick what identifies its events: reference \
numbers, a distinctive phrase, the people with the day. Search for those, \
and for how the other side would describe the same events without the \
numbers (a customer's complaint about the repair for the shop's work order). \
Numbers and exact phrases make the best searches. """ + SYNTAX + """
2. Record the documents about the same events with `found`, with how each \
bears on them, in a few words a lawyer can scan ("Dock 4's log entry for the \
same delivery"), and whether it bears on what the map is about. Prefer an \
account from another side, or a record made at the time (a log, a report, \
notes), to one that only repeats a number (a shipping notice, an invoice). \
At most three that don't bear on the map.
""" + DONE + "\n" + CHOOSE

BEARS_SYSTEM = """\
You find documents in a legal matter that bear on one question or issue, """ + ALONE + """
What counts: a document that answers it, or part of it, or says something a \
lawyer would weigh in answering it, whichever way it points. What doesn't: a \
document that only uses the same words.

How to work:
1. Turn the question into searches: the people, things, places, dates and \
acts it is about, and the words a document that answers it would use. \
""" + SYNTAX + """ One or two words alone match too much; combine them.
2. Record the documents that bear on it with `found`, with how, in a few \
words a lawyer can scan ("the driver left before anyone signed"), and \
whether it bears on what the map is about: first the ones that answer it \
most directly, either way. At most three that don't bear on the map.
""" + DONE + "\n" + CHOOSE

@dataclass(frozen=True)
class Task:
    system: str
    ask: str                     # the last line of the first message
    subject: str                 # what the room is, in the tools' descriptions
    record: str                  # what `found` records
    how: str                     # what `found`'s `how` says
    headers: bool                # whether a hit only in an email's headers counts
    clustered: bool = False      # finds go in clusters, by focus (explore.focus_rooms), not straight to the room


TASKS = {
    "mentions": Task(SYSTEM, "Find the documents that mention them.", "this person",
                     "a document that mentions the person", "how it mentions them", headers=False, clustered=True),
    "related": Task(RELATED_SYSTEM, "Find the documents about the same events.", "this document",
                    "a document about the same events", "how it bears on the same events", headers=True),
    "bears": Task(BEARS_SYSTEM, "Find the documents that bear on it.", "this question",
                  "a document that bears on the question or issue", "how it bears on it", headers=True),
}


def tools(task: Task, clusters: list[str] | None = None) -> list[dict]:
    """The worker's tools; ``clusters``: the keys a clustered task's `found` files under (f1…, other)."""
    where = ({"cluster": {"type": "string", "enum": list(clusters),
                          "description": "the focus it bears on (f1, f2…), or other"}} if task.clustered else
             {"bears_on_map": {"type": "boolean", "description": "whether it bears on what the map is about"}})
    return [
    {"name": "search", "strict": True,
     "description": "Keyword search over the matter's documents. Returns the documents with a hit"
                    + ("" if task.headers else " outside the email headers")
                    + (", those that touch a focus first (`about`: which), then newest first" if task.clustered
                       else ", newest first") + ", each with an id (d1, d2…) and snippets around the hits. "
                    f"Documents already on the map next to {task.subject} are left out and counted.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["query"],
                      "properties": {"query": {"type": "string", "description": "the search, in keyword syntax"}}}},
    {"name": "read", "strict": True,
     "description": "The words around the hits in one document from a search, to see what it says.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["id"],
                      "properties": {"id": {"type": "string", "description": "a document id from a search: d1, d2…"}}}},
    {"name": "found", "strict": True,
     "description": f"Record {task.record}. It is added to the map at once.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["id", "how", *where],
                      "properties": {"id": {"type": "string", "description": "a document id from a search"},
                                     "how": {"type": "string",
                                             "description": f"{task.how}, at most about 12 words"},
                                     **where}}},
    {"name": "done", "strict": True,
     "description": "Finish, with one or two sentences on what you found and what you didn't look for.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["summary"],
                      "properties": {"summary": {"type": "string"}}}},
    ]


TOOLS = tools(TASKS["mentions"], ["f1", "other"])


@dataclass
class Doc:
    id: str
    doc: str                     # sha256:…
    row: dict
    hits: list                   # (start, end) in the primary layer's text, outside the headers
    screened: bool = False
    copies: set = field(default_factory=set)


@dataclass
class Job:
    m: Matter
    map: str
    room: str
    path: list = field(default_factory=list)       # titles of the rooms the user came through
    limits: Limits = field(default_factory=Limits)
    model: str = MODEL
    task: str = "mentions"

    def __post_init__(self):
        self.docs: dict[str, Doc] = {}             # d1 -> Doc
        self.by_hash: dict[str, str] = {}
        self.by_text: dict[str, str] = {}          # a copy's text -> the id of the first copy seen
        self.finds: dict[str, str] = {}            # id -> how
        self.relevant: set[str] = set()            # of those, the ones that bear on what the map is about
        self.cluster: dict[str, str] = {}          # clustered: id -> f1, f2… or other
        self.focus: dict[str, dict] = {}           # clustered: f1 -> the focus room
        self.touch: dict[str, set[str]] = {}       # clustered: f1 -> the documents (sha256:…) it touches on the map
        self.applied: set[str] = set()
        self.searches: list[str] = []
        self.reads = 0
        self.usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        self.summary = None
        self.started = time.monotonic()
        self.stop = False
        self.before = 0                            # found by earlier looks (run)
        self.spec = TASKS[self.task]

    # -- the room and what it is about -------------------------------------------------------

    def context(self) -> str:
        header, rooms = ex.load(self.m, self.map)
        r = ex.find(rooms, self.room)
        if r is None or r["kind"] not in ex.WORK_KINDS[self.task]:
            kinds = " or ".join(ex.WORK_KINDS[self.task])
            raise ex.ExploreError(f"no {kinds} room {self.room!r} in map {self.map}")
        self.title = r["title"]
        adj = ex.adjacency(rooms)[r["room"]]
        # what's on the map next to it already: left out of the searches
        self.known = {rooms[o]["ref"].removeprefix("doc:") for o, _, _ in adj if rooms[o]["kind"] == "doc"}
        if r["kind"] == "doc":
            self.known.add(r["ref"].removeprefix("doc:"))
        for c in ex.clusters_of(rooms, r):         # what earlier looks filed in its clusters
            self.known |= {rooms[d]["ref"].removeprefix("doc:") for d in ex.cluster_docs(rooms, c)}
        self.known_text = {t for t in map(self.text_key, self.known) if t}
        lines = {"mentions": self.person, "related": self.document, "bears": self.question}[self.task](r, rooms, adj)
        if self.spec.clustered:
            lines += self.focus_lines(r, rooms)
        others = [f"{rooms[o]['title']} ({rel})" if rel else rooms[o]["title"]
                  for o, rel, _ in adj if rooms[o]["kind"] != "doc"][:12]
        lobby = rooms.get("lobby") or {}
        lines += [*(["Next to it on the map: " + "; ".join(others)] if others and self.task != "mentions" else []),
                  f"The map is about: {header.get('title') or self.map}"
                  + (f" ({lobby['note']})" if lobby.get("note") else ""),
                  *(["The lawyer came here through: " + " › ".join(self.path[-6:])] if self.path else []),
                  f"{len(self.known)} documents are on the map next to "
                  + ("them already (emails they sent or received, and others)" if self.task == "mentions" else "it already")
                  + ": searches leave these out.",
                  f"Limits: {self.limits.searches} searches, {self.limits.reads} reads, "
                  + (f"{self.limits.per_focus} documents found for each focus and {self.limits.other} for other, "
                     f"{self.limits.clustered_finds} in all." if self.spec.clustered else
                     f"{self.limits.finds} documents found.")]
        return "\n".join(lines)

    def focus_lines(self, r, rooms) -> list[str]:
        """What the lawyer is looking into next to the room (explore.focus_rooms), as f1, f2…, and the
        documents each touches on the map already: a search room's hits, a list's rows, the documents
        next to it, or next to its entities. What a result touches is the code's, not the model's."""
        ctx = ex.Ctx(self.m)
        adj = ex.adjacency(rooms)
        lines = ["What the lawyer is looking into here, to file each document under (the cluster):"]
        for i, f in enumerate(ex.focus_rooms(rooms, r), 1):
            k = f"f{i}"
            self.focus[k] = f
            docs = {rooms[o]["ref"] for o, _, _ in adj[f["room"]] if rooms[o]["kind"] == "doc"}
            try:
                near = ex.neighbours(ctx, f, rooms) if f["kind"] in ("search", "list", "issue") else []
            except Exception:
                near = []
            for ref, _ in near:
                if ref.startswith("doc:"):
                    docs.add(ref)
                elif ref.startswith("entity:"):                # an issue's entities: what rests on them
                    try:
                        docs |= {x for x, _ in ex.neighbours(ctx, {"kind": "entity", "ref": ref, "room": ref}, rooms)
                                 if x.startswith("doc:")}
                    except Exception:
                        pass
            self.touch[k] = {d.removeprefix("doc:") for d in docs}
            what = {"lobby": " (the map's subject)", "issue": " (an issue)", "question": " (a question)"}.get(f["kind"], "")
            lines.append(f"{k}: {f['title']}{what}" + (f": {f['note']}" if f.get("note") else ""))
        lines.append("other: none of these: who they are, and what else they do")
        return lines

    def person(self, r, rooms, adj) -> list[str]:
        names, addrs = {r["title"]}, set()
        if r["kind"] == "person":
            addrs.add(r["ref"].removeprefix("person:"))
        else:
            try:
                ctx = ex.Ctx(self.m)
                node = ctx.g.nodes.get(r["ref"]) or {}
                for a in node.get("aliases") or []:
                    (addrs if "@" in a else names).add(a)
            except Exception:
                pass
        for o, rel, _ in adj:                      # the person's own addresses, if the map has them
            if rooms[o]["kind"] == "person" and rel in ("email address", "is"):
                addrs.add(rooms[o]["ref"].removeprefix("person:"))
        return [f"The person: {r['title']}" + (f" ({r['sub']})" if r.get("sub") else ""),
                "Names: " + "; ".join(sorted(names)),
                *(["Email addresses: " + ", ".join(sorted(addrs))] if addrs else []),
                *([f"Claude's note on them: {r['note']}"] if r.get("note") else [])]

    def document(self, r, rooms, adj) -> list[str]:
        """The document, and the start of its text: what identifies its events is in the words."""
        h = r["ref"].removeprefix("doc:")
        if privscreen.screen(self.m, h):
            raise ex.ExploreError("this document is held back for possible privilege: an agent can't read it")
        text = self.text_key(h) or ""
        n = self.limits.doc_chars
        return [f"The document: {r['title']}" + (f" ({r['sub']})" if r.get("sub") else ""),
                *([f"Claude's note on it: {r['note']}"] if r.get("note") else []),
                "Its text" + (f" (the first {n} characters)" if len(text) > n else "") + ":",
                "<document>\n" + text[:n].strip() + "\n</document>"]

    def question(self, r, rooms, adj) -> list[str]:
        what = "question" if r["kind"] == "question" else "issue"
        return [f"The {what}: {r['title']}",
                *([f"Claude's note on it: {r['note']}"] if r.get("note") else [])]

    def text_key(self, h: str) -> str | None:
        """Copies of a document (one email in two mailboxes) have the same text: one is enough."""
        st = self.m.state
        layer = st.primary_layer(st.documents[h]) if h in st.documents else None
        return layer.text if layer else None

    # -- tools -----------------------------------------------------------------------------------

    def search(self, query: str) -> dict:
        from .search import Options, Searcher
        if len(self.searches) >= self.limits.searches:
            return {"error": "search limit reached: record what you found and call done"}
        if query in self.searches:
            return {"error": "searched that already"}
        self.searches.append(query)
        emit(type="progress", step="search", query=query, searches=len(self.searches))
        s = Searcher(self.m, Options())
        try:
            header, items = s.keyword(query)
            header, items = s.finish(header, items)
        except Exception as e:                 # a query the syntax doesn't take: say so, to try again
            return {"error": f"bad query: {e}"}
        held = privscreen.screened(self.m, {it["loc"].removeprefix("doc:") for it in items})
        out, header_only, known, screened = [], 0, 0, 0
        items.sort(key=lambda it: str((it.get("doc") or {}).get("date") or ""), reverse=True)
        if self.touch:                         # what touches a focus first: the rest are many, and mostly beside it
            items.sort(key=lambda it: not self.about(it["loc"].removeprefix("doc:")))
        for it in items:
            h = it["loc"].removeprefix("doc:")
            body = [x for x in it.get("hits") or [] if self.spec.headers or "header" not in (x.get("in") or [])]
            if not body:
                header_only += 1
                continue
            tk = self.text_key(h)
            if h in self.known or tk in self.known_text:
                known += 1
                continue
            first = self.by_text.get(tk) if tk else None
            if first and self.docs[first].doc != h:
                self.docs[first].copies.add(h)
                continue
            if h in held:
                screened += 1
                continue
            if len(out) >= self.limits.results:
                continue
            i = self.by_hash.get(h)
            if not i:
                i = f"d{len(self.docs) + 1}"
                self.by_hash[h] = i
                self.docs[i] = Doc(i, h, it.get("doc") or {}, [])
                if tk:
                    self.by_text[tk] = i
            d = self.docs[i]
            for x in body:
                c = ((x.get("loc") or {}).get("select") or {}).get("char")
                if c and tuple(c) not in d.hits:
                    d.hits.append(tuple(c))
            row = d.row
            out.append({"id": i, "date": str(row.get("date") or "")[:10], "kind": row.get("kind"),
                        "title": row.get("subject") or row.get("name"),
                        **({"from": row["from"][0]} if row.get("from") else {}),
                        **({"about": self.about(h)} if self.about(h) else {}),
                        **({"found": True} if i in self.finds else {}),
                        **({"copies": len(d.copies)} if d.copies else {}),
                        "snippets": [(x.get("snippet") or {}).get("text", "") for x in body[:2]]})
        total = len(items) - header_only
        return {"query": query, "documents": total, "shown": len(out),
                **({"more_not_shown": total - known - screened - len(out)} if total - known - screened > len(out) else {}),
                **({"only_in_headers": header_only} if header_only else {}),
                **({"on_the_map_already": known} if known else {}),
                **({"held_back_for_privilege": screened} if screened else {}),
                "results": out}

    def about(self, h: str) -> list[str]:
        """The focuses (f1…) a document touches on the map, or a copy of it does."""
        tk = self.text_key(h)
        return [k for k, ds in self.touch.items() if h in ds or (tk and any(self.text_key(d) == tk for d in ds if d != h))]

    def read(self, i: str) -> dict:
        d = self.docs.get(i)
        if not d:
            return {"error": f"no document {i}: use an id from a search"}
        if self.reads >= self.limits.reads:
            return {"error": "read limit reached: decide from the snippets"}
        if privscreen.screen(self.m, d.doc):
            return {"error": "held back for possible privilege: don't use it"}
        self.reads += 1
        emit(type="progress", step="read", id=i, title=d.row.get("subject") or d.row.get("name"), reads=self.reads)
        st = self.m.state
        layer = st.primary_layer(st.documents[d.doc]) if d.doc in st.documents else None
        text = layer.text if layer else ""
        if not text:
            return {"error": "no text"}
        # the words around each hit, merged, up to the limit
        span = max(200, self.limits.read_chars // max(1, 2 * len(d.hits)))
        wins = sorted((max(0, a - span), min(len(text), b + span)) for a, b in d.hits) or [(0, self.limits.read_chars)]
        merged = []
        for a, b in wins:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        parts, n = [], 0
        for a, b in merged:
            if n >= self.limits.read_chars:
                break
            piece = text[a:b][: self.limits.read_chars - n]
            parts.append(("…" if a else "") + piece + ("…" if b < len(text) else ""))
            n += len(piece)
        return {"id": i, "title": d.row.get("subject") or d.row.get("name"), "text": "\n[…]\n".join(parts)}

    def found(self, i: str, how: str, relevant: bool = True, cluster: str | None = None) -> dict:
        if i not in self.docs:
            return {"error": f"no document {i}: use an id from a search"}
        if self.spec.clustered:
            return self.file(i, how, cluster or "other")
        if len(self.finds) >= self.limits.finds and i not in self.finds:
            return {"error": "enough found: call done"}
        if not relevant and i not in self.finds and len(self.finds) - len(self.relevant) >= self.limits.aside:
            return {"error": f"{self.limits.aside} recorded already that don't bear on the map: "
                             "record only those that do"}
        if relevant:
            self.relevant.add(i)
        self.finds[i] = " ".join(how.split())[:120]
        d = self.docs[i]
        emit(type="progress", step="found", id=i, title=d.row.get("subject") or d.row.get("name"),
             how=self.finds[i], found=len(self.finds))
        return {"recorded": i, "found": len(self.finds)}

    def file(self, i: str, how: str, cluster: str) -> dict:
        """Record a find in a cluster, each with its own budget: a focus's documents are what the lawyer
        wants first; the others only say who the person is."""
        if cluster != "other" and cluster not in self.focus:
            return {"error": f"no cluster {cluster}: use one of {', '.join([*self.focus, 'other'])}"}
        if i not in self.finds:
            if len(self.finds) >= self.limits.clustered_finds:
                return {"error": "enough found: call done"}
            cap = self.limits.other if cluster == "other" else self.limits.per_focus
            if sum(1 for c in self.cluster.values() if c == cluster) >= cap:
                return {"error": f"{cap} recorded under {cluster} already: record only the others"}
        self.cluster[i] = cluster
        if cluster != "other":
            self.relevant.add(i)
        self.finds[i] = " ".join(how.split())[:120]
        d = self.docs[i]
        emit(type="progress", step="found", id=i, title=d.row.get("subject") or d.row.get("name"),
             how=self.finds[i], cluster=cluster, found=len(self.finds))
        return {"recorded": i, "cluster": cluster, "found": len(self.finds)}

    # -- the map ---------------------------------------------------------------------------------

    def apply(self):
        """Join what was found since last time to the room, on a fresh copy of the map."""
        new = [i for i in self.finds if i not in self.applied]
        if not new:
            return []
        with ex.lock(self.m, self.map):
            header, rooms = ex.load(self.m, self.map)
            r = ex.find(rooms, self.room)
            ctx = ex.Ctx(self.m, BY)
            added = []
            for i in new:
                d = self.docs[i]
                dr = ex.room_for(ctx, rooms, "doc:" + d.doc)
                if self.spec.clustered:              # in its cluster, made if need be (explore.cluster_room)
                    f = self.focus.get(self.cluster.get(i, "other"))
                    c = ex.cluster_room(rooms, r, rooms.get(f["room"]) if f else None, BY)
                    ex._join(c, dr, "in it", BY)
                    n = len(ex.cluster_docs(rooms, c))
                    c["sub"] = f"{n} {'document' if n == 1 else 'documents'}"
                else:
                    ex._join(r, dr, ex.TASKS[self.task]["rel"], BY)
                if not dr.get("note"):
                    dr["note"], dr["by"] = self.finds[i], BY
                added.append(dr["room"])
            w = r.setdefault("work", {}).setdefault(self.task, {})
            w["found"] = self.before + len(self.finds)
            ex.save(self.m, self.map, header, rooms)
        self.applied.update(new)
        return added

    def show(self):
        """The map again in the pane showing it, if the viewer is running.

        Failing is a bug, or the viewer closed mid-job (the map has what was
        found, for next time): either way, only for the log. The viewer copies
        a worker's stderr to its own (run/viewer.log); not to the model, not
        to the user."""
        from .cli import _explore_show
        try:
            r = _explore_show(self.m, self.map)
            err = r.get("note") if isinstance(r, dict) else None    # _explore_show's "the viewer isn't running"
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        if err:
            print(f"worker {self.map}/{self.room}: map not redrawn: {err}", file=sys.stderr, flush=True)

    # -- the loop --------------------------------------------------------------------------------

    def cost(self) -> float:
        return sum(self.usage[k] * PRICE[k] for k in self.usage) / 1e6

    def record(self, resp, took):
        u = resp.usage
        n = {"input": u.input_tokens or 0, "output": u.output_tokens or 0,
             "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
             "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
        for k, v in n.items():
            self.usage[k] += v
        try:
            from .audit import AuditLog, audit_dir
            AuditLog(audit_dir(self.m)).append(source="worker", kind="model-request", model=self.model,
                                               task=self.task, map=self.map, room=self.room, tokens=n,
                                               stop=resp.stop_reason, ms=int(took * 1000),
                                               request_id=getattr(resp, "_request_id", None))
        except OSError:
            pass

    def run(self):
        import anthropic
        key = keys.get("anthropic")
        if not key:
            raise RuntimeError("no Anthropic API key: add one in the launcher (or set ANTHROPIC_API_KEY)")
        intro = self.context()
        # looking again (#109): what was found before is on the map already, so this finds what's new;
        # the room's count is of every look
        prev = ex.work_of(ex.find(ex.load(self.m, self.map)[1], self.room) or {}, self.task) or {}
        self.before = int(prev.get("found") or 0)
        if self.before:
            intro += (f"\nAn agent looked before ({str(prev.get('at') or prev.get('since') or '')[:10]}) and found "
                      f"{self.before}: they are among the documents on the map. Look for what's new.")
        ex.set_work(self.m, self.map, self.room, self.task, state="running", since=ex._now(), found=self.before,
                    model=self.model)
        emit(type="start", room=self.room, title=self.title, model=self.model)
        client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=60)
        messages = [{"role": "user", "content": intro + "\n\n" + self.spec.ask}]
        system, tool_defs = self.spec.system, tools(self.spec, [*self.focus, "other"])
        state = "done"
        try:
            for turn in range(self.limits.turns):
                if self.stop:
                    raise Stopped
                if time.monotonic() - self.started > self.limits.seconds:
                    self.summary = self.summary or "stopped at the time limit"
                    break
                t0 = time.monotonic()
                resp = client.messages.create(model=self.model, max_tokens=4000, system=system, tools=tool_defs,
                                              output_config={"effort": "low"}, messages=messages)
                self.record(resp, time.monotonic() - t0)
                if resp.stop_reason == "refusal":
                    raise RuntimeError("the model declined this search")
                messages.append({"role": "assistant", "content": resp.content})
                uses = [b for b in resp.content if b.type == "tool_use"]
                if not uses:
                    break
                results, finished = [], False
                for b in uses:
                    out = self.call(b.name, b.input)
                    if b.name == "done":
                        finished = True
                    results.append({"type": "tool_result", "tool_use_id": b.id,
                                    "content": json.dumps(out, ensure_ascii=False),
                                    **({"is_error": True} if "error" in out else {})})
                messages.append({"role": "user", "content": results})
                if self.apply():
                    self.show()
                if finished:
                    break
                if turn == self.limits.turns - 2:          # one turn left: say so
                    messages[-1]["content"].append({"type": "text", "text": "Last turn: record what's left and call done."})
        except Stopped:
            state = "stopped"
        except Exception as e:
            state, self.summary = "failed", f"{type(e).__name__}: {e}"[:300]
            raise
        finally:
            added = self.apply()
            w = ex.set_work(self.m, self.map, self.room, self.task, state=state, at=ex._now(),
                            found=self.before + len(self.finds), found_last=len(self.finds), searched=self.searches, reads=self.reads,
                            summary=self.summary, cost_usd=round(self.cost(), 5), model=self.model)
            self.show()
        emit(type="done", state=state, found=len(self.finds), before=self.before, searches=len(self.searches), reads=self.reads,
             summary=self.summary, cost_usd=w["cost_usd"], tokens=self.usage)
        return w

    def call(self, name: str, args: dict) -> dict:
        try:
            if name == "search":
                return self.search(str(args.get("query", "")).strip())
            if name == "read":
                return self.read(str(args.get("id", "")))
            if name == "found":
                return self.found(str(args.get("id", "")), str(args.get("how", "")), bool(args.get("bears_on_map", True)),
                                  args.get("cluster"))
            if name == "done":
                self.summary = " ".join(str(args.get("summary", "")).split())[:500] or None
                return {"ok": True}
        except Exception as e:                     # a tool's failure is the model's to work around
            return {"error": f"{type(e).__name__}: {e}"}
        return {"error": f"no tool {name}"}


def run(m: Matter, task: str, name: str, room: str, path=None) -> dict:
    if task not in TASKS:
        raise ValueError(f"no task {task!r}: the tasks are {', '.join(TASKS)}")
    job = Job(m, name, room, list(path or []), task=task)

    def stop(*_):
        # between turns this ends the loop; in the middle of a request it ends the request
        if not job.stop:
            job.stop = True
            raise Stopped
    before = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        return job.run()
    except Exception as e:
        emit(type="error", error=str(e))
        raise
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)
