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
from .usage import cost as price
from .matter import Matter

MODEL = "claude-haiku-5-5"
BY = "worker:haiku"


@dataclass
class Limits:
    turns: int = 10
    searches: int = 8
    reads: int = 8
    finds: int = 12
    aside: int = 3               # found that don't bear on the map's subject
    per_focus: int = 12          # clustered: found for one focus
    near_days: int = 3           # near: the days either side of the date whose documents are looked at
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
# how the agents search (Job.search): by words and meaning, ranked; "near" lists a day's documents by keyword
SYNTAX = """Search in plain words: the documents that match most of them, or say \
the same thing in other words, come first; a word that isn't in a document \
ranks it lower but doesn't leave it out. Put an exact phrase in "quotes". \
AND, OR, NOT, w/5 (within 5 words) and a trailing * work too, and make the \
search strict."""
KEYWORD_SYNTAX = """Keyword syntax: "exact phrase", OR, AND, NOT, w/5 (within 5 words), \
trailing * for prefixes."""
# for the tasks whose searches can turn up more than they may record (related, bears)
CHOOSE = """\
The documents you may record are few: spend them on what the lawyer would \
most want to see, not on what a search listed first (results are ranked by \
how well they match your words, which isn't always what matters most). Search from more than one side before you record: \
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
part of their address before the @. """ + SYNTAX + """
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
""" + SYNTAX + """
2. Record the documents that bear on it with `found`, with how, in a few \
words a lawyer can scan ("the driver left before anyone signed"), and \
whether it bears on what the map is about: first the ones that answer it \
most directly, either way. At most three that don't bear on the map.
""" + DONE + "\n" + CHOOSE

NEAR_SYSTEM = """\
You find documents in a legal matter from around one date, """ + ALONE + """
The documents you can search are only those dated near the date, or whose \
text mentions a day near it: the code found them, and `search` looks only \
among them. An empty query lists them all, those that touch a focus first, \
then the nearest to the date. Most are beside the point: a busy week has \
many documents. What the lawyer wants is what happened then that bears on \
what they are looking into here (the focuses, f1, f2…, listed below).

How to work:
1. List them (an empty query), then search among them for the people, \
things and acts of the focuses. """ + KEYWORD_SYNTAX + """
2. Record the documents that say what happened then with `found`, with \
how, in a few words a lawyer can scan ("Dock 4 logs an unlabeled pallet at \
14:52"), and the cluster it goes in: the focus it bears on, or `other`. A \
result's `about` says which focus it touches on the map already: take it \
unless the document says otherwise. Prefer a record made at the time (a \
log, a report, an email that day) to one that only mentions the date in \
passing. `other` is for what else happened then that a lawyer might want \
to know: the few that matter most. A document about a focus goes under it \
even when it was written later (a deposition about that day). Record every \
one that bears on a focus: what you leave out, the lawyer won't see. In \
`done`, name a cluster by what it is about, not f1.
""" + DONE + """
Look from more than one side before you finish: the people, the places, the \
records kept that day (logs, rosters, camera notes, reports). `read` one \
when its snippets don't make clear what it says.
"""

LOOKUP_SYSTEM = """\
You look up one name in a legal matter's documents for a lawyer reading \
one of them, """ + ALONE + """
What they want is who or what it is in this matter: shown when they hover \
the name, so they needn't stop reading to find out. The passage where they \
met it is below.

How to work:
1. Search for the name, its other spellings, and what the passage says \
about it (a title, a company, a role). """ + SYNTAX + """
2. Record with `found` the few documents that best show who or what it is \
(at most four): a signature block, an introduction, a list of staff, a \
contract's parties, the email where they explain their part. `how`: what it \
shows, in a few words ("signs as receiving clerk at Dock 4").
3. Call `done` with the summary: one or two sentences, who or what it is \
and its part in the matter, as the documents say. Where they only suggest \
it, say "appears to". Don't guess beyond them: a name like another (an \
initial, a surname) isn't the same person unless a document says so. Say \
it in your own words, without quoting: the passages you recorded are shown \
beside it. If the documents say little, say that.
"""

OTHERWISE_SYSTEM = """\
You check one passage in a legal matter's documents for a lawyer, who has \
selected it and asked: does anything say otherwise? """ + ALONE + """
What they want is the other documents that bear on whether what the passage \
says is so: those that contradict it or tell it differently (another date, \
amount, person, order of events, or account of who knew what), those that \
confirm it on their own, and those that add something that changes how it \
reads. Disagreement matters most: look hardest for it.

How to work:
1. Work out what the passage claims that could be checked: who, what, when, \
how much. The words around it and the document it is in are below.
2. Search from several sides: the people, the things (order numbers, items, \
places), the dates, and the words someone telling it differently would use. \
""" + SYNTAX + """ A document that only quotes the passage (a reply with it \
below) doesn't confirm it: `quotes_it` marks those. Look for independent ones. \
Use most of your searches (at least five, each from a different side) before \
you finish, and read the documents most likely to tell it differently: \
records made at the time (logs, receipts, delivery records, reports) and \
later accounts (memos, letters, testimony).
3. `read` a document before you record it: snippets mislead. Record with \
`found` each one that bears on the passage: `stance` disagrees, agrees or \
adds; `how`, what it says, in your own words, at most about 20 ("the log has \
the pallet arriving at 14:52, not the morning"); and `where`, the first words \
of the part of it that shows this, exactly as written (five to ten).
4. Call `done` with the answer: one or two sentences, in your own words \
without quoting, on whether anything says otherwise and what. Say how far \
you looked and what you didn't find. Name documents by what they are ("the \
receiving report of 24 Feb"), never by their ids. Where the documents only \
suggest, say "appears". Don't decide who is right: set out what each side says.
"""


@dataclass(frozen=True)
class Task:
    system: str
    ask: str                     # the last line of the first message
    subject: str                 # what the room is, in the tools' descriptions
    record: str                  # what `found` records
    how: str                     # what `found`'s `how` says
    headers: bool                # whether a hit only in an email's headers counts
    clustered: bool = False      # finds go in clusters, by focus (explore.focus_rooms), not straight to the room
    lookup: bool = False         # an entity, not a map: what is found is its evidence (Lookup)


TASKS = {
    "mentions": Task(SYSTEM, "Find the documents that mention them.", "this person",
                     "a document that mentions the person", "how it mentions them", headers=False, clustered=True),
    "related": Task(RELATED_SYSTEM, "Find the documents about the same events.", "this document",
                    "a document about the same events", "how it bears on the same events", headers=True),
    "bears": Task(BEARS_SYSTEM, "Find the documents that bear on it.", "this question",
                  "a document that bears on the question or issue", "how it bears on it", headers=True),
    "near": Task(NEAR_SYSTEM, "Find what happened around the date.", "this room",
                 "a document from around the date", "what it says happened then", headers=True, clustered=True),
    "lookup": Task(LOOKUP_SYSTEM, "Find who or what it is.", "the name",
                   "a document that shows who or what it is", "what it shows", headers=True, lookup=True),
    "otherwise": Task(OTHERWISE_SYSTEM, "Find what says otherwise, and what agrees.", "the passage",
                      "a document that bears on the passage", "what it says", headers=True, lookup=True),
}


def cached(messages: list[dict]) -> list[dict]:
    """The conversation, its end marked for the prompt cache. Each turn resends everything before it (the
    tools, the instructions, every search's results); marked, a turn reads all that from the cache
    (a tenth of the price) and pays in full only for what is new. Only the request's copy is marked: the
    marker moves to the new end each turn, so there is never more than one."""
    last = messages[-1]
    blocks = last["content"]
    blocks = [{"type": "text", "text": blocks}] if isinstance(blocks, str) else list(blocks)
    blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
    return [*messages[:-1], {**last, "content": blocks}]


def tools(task: Task, clusters: list[str] | None = None) -> list[dict]:
    """The worker's tools; ``clusters``: the keys a clustered task's `found` files under (f1…, other)."""
    where = ({"cluster": {"type": "string", "enum": list(clusters),
                          "description": "the focus it bears on (f1, f2…), or other"}} if task.clustered else
             {} if task.lookup else
             {"bears_on_map": {"type": "boolean", "description": "whether it bears on what the map is about"}})
    return [
    {"name": "search", "strict": True,
     "description": ("Keyword search among the documents from around the date only (an empty query lists them "
                     "all); each says where it mentions a day near the date (`mentions`). Returns the documents"
                     if task is TASKS.get("near") else
                     "Search the matter's documents by words and meaning. Returns the documents that match best")
                    + ("" if task.headers else " outside the email headers")
                    + (", those that touch a focus first (`about`: which), then nearest the date" if task is TASKS.get("near")
                       else ", those that touch a focus first (`about`: which), then best first" if task.clustered
                       else ", best first") + ", each with an id (d1, d2…) and snippets around the hits."
                    + ("" if task.lookup else f" Documents already on the map next to {task.subject} are left out and counted."),
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["query"],
                      "properties": {"query": {"type": "string", "description": "the search: plain words, \"exact phrases\""}}}},
    {"name": "read", "strict": True,
     "description": "The words around the hits in one document from a search, to see what it says.",
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["id"],
                      "properties": {"id": {"type": "string", "description": "a document id from a search: d1, d2…"}}}},
    {"name": "found", "strict": True,
     "description": f"Record {task.record}. " + ("It is shown beside the summary, as its evidence." if task.lookup
                                                   else "It is added to the map at once."),
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["id", "how", *where],
                      "properties": {"id": {"type": "string", "description": "a document id from a search"},
                                     "how": {"type": "string",
                                             "description": f"{task.how}, at most about 12 words"},
                                     **where}}},
    {"name": "done", "strict": True,
     "description": ("Finish, with the summary: one or two sentences on who or what it is in the matter, "
                     "in your own words" if task.lookup else
                     "Finish, with one or two sentences on what you found and what you didn't look for."),
     "input_schema": {"type": "object", "additionalProperties": False, "required": ["summary"],
                      "properties": {"summary": {"type": "string"}}}},
    ]


TOOLS = tools(TASKS["mentions"], ["f1", "other"])


def near_docs(m: Matter, lo, hi) -> dict[str, list[dict]]:
    """The documents a "near" job may look at: those dated from ``lo`` to ``hi`` (dates), and those
    whose text mentions a day in it (the dates index: a date without a year is read against the
    document's own); each with those mentions ({start, end, form})."""
    from datetime import timedelta
    from . import dates
    from .index import open_index
    st = m.state
    dds = dates.doc_dates(m)
    out: dict[str, list] = {}
    for d, dd in dds.items():
        day = dates._day(dd.get("date"))
        if day and lo <= day <= hi:
            out.setdefault(d, [])
    idx = open_index(m, "dates")
    idx.check_settings()
    if idx.behind():
        idx.update()
    noyear = sorted({f"--{lo + timedelta(days=n):%m-%d}" for n in range((hi - lo).days + 1)})
    rows = idx.db.execute(f"SELECT text_hash, data FROM mentions WHERE (date >= ? AND date <= ?) OR date IN "
                          f"({','.join('?' * len(noyear))})", [lo.isoformat(), hi.isoformat(), *noyear]).fetchall()
    if not rows:
        return out
    by_text: dict[str, list] = {}
    for d in st.live_documents():
        layer = st.primary_layer(st.documents[d])
        if layer:
            by_text.setdefault(layer.text, []).append(d)
    for text, data in rows:
        x = json.loads(data)
        for d in by_text.get(text, []):
            anchor = (dds.get(d) or {}).get("date")
            when = x.get("date") if x.get("kind") == "absolute" else dates.resolve(x, anchor)
            if not when and not anchor and str(x.get("date") or "").startswith("--"):
                # an undated document's "2/24": the window's year, rather than none
                when = next((f"{y}{x['date'][1:]}" for y in {lo.year, hi.year}
                             if (t := dates._day(f"{y}{x['date'][1:]}")) and lo <= t <= hi), None)
            day = dates._day(when)
            if day and lo <= day <= hi:
                out.setdefault(d, []).append({"start": x["start"], "end": x["end"], "form": x.get("form")})
    return out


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
    date: str | None = None      # near: the day (YYYY-MM-DD), and the last day of a range
    until: str | None = None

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
        self.spent = 0.0                           # $, each request priced on its own (usage.cost)
        self.summary = None
        self.started = time.monotonic()
        self.stop = False
        self.before = 0                            # found by earlier looks (run)
        self.spec = TASKS[self.task]
        self.wkey = ex.work_key(self.task, self.date)  # where the room keeps this job's record
        self.near: dict[str, list] = {}            # near: the documents it may look at -> the date mentions in them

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
        lines = {"mentions": self.person, "related": self.document, "bears": self.question,
                 "near": self.around}[self.task](r, rooms, adj)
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
        fs = ex.focus_rooms(rooms, r)
        if self.task == "near":                    # the room whose timeline it is, then what is next to it
            fs = [r] + [f for f in fs if f["kind"] != "lobby"][:2]
        for i, f in enumerate(fs, 1):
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
            if f is r:
                what = f" (the {'document' if r['kind'] == 'doc' else r['kind']} whose timeline the date is on)"
            lines.append(f"{k}: {f['title']}{what}" + (f": {f['note']}" if f.get("note") else ""))
        lines.append("other: none of these: " + ("what else happened then" if self.task == "near"
                                                  else "who they are, and what else they do"))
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

    def window(self):
        from datetime import date, timedelta
        try:
            a = date.fromisoformat(self.date or "")
            b = date.fromisoformat(self.until or self.date or "")
        except ValueError:
            raise ex.ExploreError(f"not a date: {self.date!r} (YYYY-MM-DD)")
        n = timedelta(days=self.limits.near_days)
        return a, max(a, b), a - n, max(a, b) + n

    def around(self, r, rooms, adj) -> list[str]:
        """The date, the room whose timeline holds it, and the documents near it (near_docs)."""
        a, b, lo, hi = self.window()
        self.near = near_docs(self.m, lo, hi)
        day = ex.day_words(a.isoformat(), b.isoformat())
        said = [d["what"] for d in r.get("dates") or [] if str(d.get("date"))[:10] == a.isoformat() and d.get("what")]
        what = {"doc": "document", "issue": "issue"}.get(r["kind"], r["kind"])
        return [f"The date: {day}" + (f" ({'; '.join(dict.fromkeys(said))[:300]})" if said else ""),
                f"On the timeline of the {what}: {r['title']}" + (f" ({r['sub']})" if r.get("sub") else ""),
                *([f"Claude's note on it: {r['note']}"] if r.get("note") else []),
                f"{len(self.near)} documents are dated {lo:%b} {lo.day} – {hi:%b} {hi.day}, {hi.year}, or mention a "
                "day in it: `search` looks only among these."]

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
        near = self.task == "near"
        # near: only among the documents from around the date; an empty query lists them all
        s = Searcher(self.m, Options(within=[{"doc": d} for d in self.near]) if near else Options(limit=60))
        try:
            if near and not query.strip():
                header, items = s.all()
            elif not query.strip():
                return {"error": "an empty query"}
            elif near:
                header, items = s.keyword(query)
            else:
                header, items = self.ranked(s, query)
            header, items = s.finish(header, items)
        except Exception as e:                 # a query the syntax doesn't take: say so, to try again
            return {"error": f"bad query: {e}"}
        held = privscreen.screened(self.m, {it["loc"].removeprefix("doc:") for it in items})
        out, header_only, known, screened = [], 0, 0, 0
        if near:                               # the nearest first
            items.sort(key=lambda it: self.distance(it["loc"].removeprefix("doc:"), it.get("doc") or {}))
        if self.touch:                         # what touches a focus first: the rest are many, and mostly beside it
            items.sort(key=lambda it: not self.about(it["loc"].removeprefix("doc:")))
        for it in items:
            h = it["loc"].removeprefix("doc:")
            body = [x for x in it.get("hits") or [] if self.spec.headers or "header" not in (x.get("in") or [])]
            if near:                           # where it mentions the day, to read around
                body += self.date_hits(s, h)
            if not body and not (near and h in self.near):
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
                        **({"mentions": [x["form"] for x in self.near[h]][:3]} if near and self.near.get(h) else {}),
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

    def distance(self, h: str, row: dict) -> tuple:
        """How near a document is: those dated in the window first, by days from the date, then
        those that only mention a day in it (written later, or undated), by their own date."""
        from datetime import date
        a, b, lo, hi = self.window()
        try:
            d = date.fromisoformat(str(row.get("date") or "")[:10])
        except ValueError:
            d = None
        if d and lo <= d <= hi:
            return (0, 0 if a <= d <= b else min(abs((d - a).days), abs((d - b).days)), "")
        return (1, 0, str(row.get("date") or "9999"))

    def date_hits(self, s, h: str) -> list[dict]:
        st = self.m.state
        layer = st.primary_layer(st.documents[h]) if h in st.documents else None
        if not layer:
            return []
        return [x for x in (s.hit(h, layer, m["start"], m["end"], check=False) for m in self.near.get(h, [])[:3]) if x]

    def about(self, h: str) -> list[str]:
        """The focuses (f1…) a document touches on the map, or a copy of it does."""
        tk = self.text_key(h)
        return [k for k, ds in self.touch.items() if h in ds or (tk and any(self.text_key(d) == tk for d in ds if d != h))]

    @staticmethod
    def ranked(s, query: str):
        """By words and meaning, best first (search.hybrid): plain words rank the results rather than all
        being required, so a question-like search still finds what it means. Keyword search where the
        matter has no meaning index."""
        from .index import open_index
        try:
            sem = open_index(s.m, "semantic", create=False)
            embedded = bool(sem and sem.indexed())
        except Exception:                      # no index, or one made with other settings
            embedded = False
        return s.hybrid(query) if embedded else s.keyword(query)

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
        text = self.m.objects.get_text(layer.text) if layer else ""      # layer.text is the text's hash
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
                    c = ex.cluster_room(rooms, r, rooms.get(f["room"]) if f else None, BY,
                                        when=self.date if self.task == "near" else None)
                    ex._join(c, dr, "in it", BY)
                    n = len(ex.cluster_docs(rooms, c))
                    c["sub"] = f"{n} {'document' if n == 1 else 'documents'}"
                else:
                    ex._join(r, dr, ex.TASKS[self.task]["rel"], BY)
                if not dr.get("note"):
                    dr["note"], dr["by"] = self.finds[i], BY
                added.append(dr["room"])
            w = r.setdefault("work", {}).setdefault(self.wkey, {})
            w["found"] = self.before + len(self.finds)
            if self.date:
                w.update(date=self.date, until=self.until or self.date)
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
        return self.spent

    def record(self, resp, took):
        u = resp.usage
        n = {"input": u.input_tokens or 0, "output": u.output_tokens or 0,
             "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
             "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
        for k, v in n.items():
            self.usage[k] += v
        self.spent += price(self.model, n) or 0.0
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
        intro = self.begin(self.context())
        emit(type="start", room=self.room, title=self.title, model=self.model)
        client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=60)
        messages = [{"role": "user", "content": intro + "\n\n" + self.spec.ask}]
        system, tool_defs = self.spec.system, self.tool_defs()
        state = "done"
        try:
            for turn in range(self.limits.turns):
                if self.stop:
                    raise Stopped
                if time.monotonic() - self.started > self.limits.seconds:
                    self.summary = self.summary or "stopped at the time limit"
                    break
                t0 = time.monotonic()
                resp = self.create(client, system, tool_defs, cached(messages))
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
                    if b.name == "done" and "error" not in out:      # a summary refused is the model's to redo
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
            self.apply()
            w = self.end(state)
            self.show()
        emit(type="done", state=state, found=len(self.finds), before=self.before, searches=len(self.searches), reads=self.reads,
             summary=self.summary, cost_usd=w["cost_usd"], tokens=self.usage)
        return w

    def tool_defs(self) -> list[dict]:
        return tools(self.spec, [*self.focus, "other"])

    def create(self, client, system, tool_defs, messages):
        """One request: Haiku, effort low."""
        return client.messages.create(model=self.model, max_tokens=4000, system=system, tools=tool_defs,
                                      output_config={"effort": "low"}, messages=messages)

    def begin(self, intro: str) -> str:
        """The room records the job as running; ``intro`` gains what an earlier look found."""
        # looking again (#109): what was found before is on the map already, so this finds what's new;
        # the room's count is of every look
        prev = ex.work_of(ex.find(ex.load(self.m, self.map)[1], self.room) or {}, self.wkey) or {}
        same = self.task != "near" or (prev.get("date"), prev.get("until")) == (self.date, self.until or self.date)
        self.before = int(prev.get("found") or 0) if same else 0
        if self.before:
            intro += (f"\nAn agent looked before ({str(prev.get('at') or prev.get('since') or '')[:10]}) and found "
                      f"{self.before}: they are among the documents on the map. Look for what's new.")
        ex.set_work(self.m, self.map, self.room, self.wkey, state="running", since=ex._now(), found=self.before,
                    model=self.model, **({"date": self.date, "until": self.until or self.date} if self.date else {}))
        return intro

    def end(self, state: str) -> dict:
        """The room records how the job ended; returns the record (with ``cost_usd``)."""
        return ex.set_work(self.m, self.map, self.room, self.wkey, state=state, at=ex._now(),
                           found=self.before + len(self.finds), found_last=len(self.finds), searched=self.searches,
                           reads=self.reads, summary=self.summary, cost_usd=round(self.cost(), 5), model=self.model)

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


@dataclass
class Lookup(Job):
    """One name looked up, for the entity card: who or what it is (#135). The user started it from
    the card, so the name is in the entity list already (the viewer adds it, as the user's); this
    writes the summary and its evidence (``see``) to it as Claude's, marked as an agent's
    (``agent``), with the user who asked (``requested_by``). A summary the user wrote isn't
    replaced: the agent's goes in the recap."""
    entity: str = ""
    doc: str | None = None       # the document the user was reading, where they met the name
    user: str = "user"

    def __post_init__(self):
        super().__post_init__()
        self.limits = Limits(turns=8, searches=5, reads=4, finds=4, seconds=120)

    def context(self) -> str:
        from . import annotations
        ann = annotations.Annotations.load(self.m)
        e = ann.entities.get(ann.entity_alias.get(self.entity, self.entity))
        if e is None:
            raise ValueError(f"no entity {self.entity}")
        self.e, self.entity, self.title = e, e["entity"], e["name"]
        self.known, self.known_text = set(), set()
        lines = [f"The name: {e['name']} ({e.get('kind') or 'other'})"]
        others = [a for a in e.get("aliases") or [] if a != e["name"]]
        if others:
            lines.append("Also written: " + "; ".join(others[:8]))
        if e.get("summary"):
            lines.append(f"What the entity list says now: {e['summary']}")
        lines += self.passage([e["name"], *others])
        lines.append(f"Limits: {self.limits.searches} searches, {self.limits.reads} reads, "
                     f"{self.limits.finds} documents found.")
        return "\n".join(lines)

    def passage(self, names: list[str]) -> list[str]:
        """Where the user met the name: the words around its first mention in their document."""
        st = self.m.state
        d = st.documents.get((self.doc or "").removeprefix("doc:"))
        layer = st.primary_layer(d) if d else None
        text = self.m.objects.get_text(layer.text) if layer else ""
        at = next((x for x in (re.search(r"\s+".join(map(re.escape, n.split())), text, re.I) for n in names if n.strip()) if x),
                  None)
        if not at:
            return []
        a, b = max(0, at.start() - 500), min(len(text), at.end() + 500)
        row = self.fields_row(self.doc)
        title = row.get("subject") or row.get("name") or "the document"
        return [f"Where the lawyer met it, in {title}:",
                ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")]

    def fields_row(self, doc) -> dict:
        from .index import open_index
        try:
            return open_index(self.m, "fields").rows().get(str(doc).removeprefix("doc:"), {})
        except Exception:
            return {}

    def begin(self, intro: str) -> str:
        if (self.e.get("looked_up") or {}).get("at"):
            intro += "\nAn agent looked it up before: look again, the matter may have more now."
        return intro

    def apply(self):
        return []

    def show(self):
        pass

    def call(self, name: str, args: dict) -> dict:
        if name == "done":
            from . import annotations
            summary = " ".join(str(args.get("summary", "")).split())[:600]
            if not summary:
                return {"error": "the summary is empty: say who or what it is, or that the documents say little"}
            if annotations.entity_check(self.m, {"summary": summary}):
                return {"error": "the summary quotes the documents' words: say it in your own words "
                                 "(the passages you recorded are shown beside it)"}
            self.summary = summary
            return {"ok": True}
        return super().call(name, args)

    def evidence(self) -> list[dict]:
        """A passage from each document found: its first hit, in its primary layer."""
        st, out = self.m.state, []
        for i in self.finds:
            d = self.docs[i]
            layer = st.primary_layer(st.documents[d.doc]) if d.doc in st.documents else None
            if layer and d.hits:
                a, b = d.hits[0]
                out.append({"doc": d.doc, "layer": layer.id, "select": {"char": [a, b]}})
            else:
                out.append({"doc": d.doc})
        return out

    def end(self, state: str) -> dict:
        from . import annotations
        written = False
        if state == "done" and self.summary:
            e = annotations.Annotations.load(self.m).entities.get(self.entity) or self.e
            mine = annotations.is_user(e.get("set_by", {}).get("summary", ""))
            req = {"op": "edit-entity", "entity": self.entity, "agent": "haiku", "requested_by": self.user,
                   ("recap" if mine else "summary"): self.summary}
            see = self.evidence()
            if see and not annotations.is_user(e.get("set_by", {}).get("see", "")):
                req["see"] = see
            try:
                annotations.write(self.m, annotations.CLAUDE, req)
                written = True
            except annotations.Refused as x:
                state, self.summary = "failed", f"couldn't record it: {x}"
        return {"state": state, "written": written, "summary": self.summary, "cost_usd": round(self.cost(), 5)}


SONNET = "claude-sonnet-5-5"
CHECKS = "checks"                # in the workspace: one file per passage checked


@dataclass
class Otherwise(Lookup):
    """A passage checked: does anything say otherwise? (#135) The user selects a passage and asks;
    Claude Sonnet searches the matter for the documents that contradict it, confirm it on their own,
    or add to it, and records each with its stance and the place in it that shows this. What it
    found is kept in ``workspace/checks/ID.json``, where the viewer shows it beside the document,
    and Claude can read it."""
    layer: str | None = None
    chars: tuple = (0, 0)
    deeper: str | None = None          # a check to look further for: its id (the user asked to dig deeper)

    def __post_init__(self):
        Job.__post_init__(self)
        self.limits = Limits(turns=14, searches=10, reads=10, finds=10, seconds=300, read_chars=3000)
        self.model = SONNET
        self.stance: dict[str, str] = {}
        self.where: dict[str, str] = {}
        self.quotes: dict[str, bool] = {}
        self.read_docs: list[dict] = []        # what it read: {doc, title}, so the user sees how far it looked
        self.prior: dict | None = None
        self.check = "c_" + time.strftime("%Y%m%d%H%M%S") + "_" + __import__("secrets").token_hex(3)

    def earlier(self) -> list[str]:
        """The earlier rounds of this check, for the agent digging deeper: what they did and found."""
        if not self.deeper:
            return []
        if not re.fullmatch(r"c_[0-9a-z_]+", self.deeper):
            raise ValueError("no such check")
        p = self.m.workspace / CHECKS / f"{self.deeper}.json"
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("no such check: it may have been removed") from None
        if rec.get("doc") != self.doc or (rec.get("select") or {}).get("char") != list(self.chars):
            raise ValueError("that check is of another passage")
        self.prior, self.check = rec, rec["check"]
        # the documents it found are found: not recorded again
        self.known_found = {(f.get("loc") or {}).get("doc") for f in rec.get("finds") or []}
        n = rec.get("rounds") or 1
        lines = [f"An agent checked this passage before ({'once' if n == 1 else f'{n} times'}). The lawyer asked to dig deeper.",
                 "It searched: " + "; ".join(rec.get("searched") or []) + ".",
                 "It read: " + ("; ".join(r.get("title") or "?" for r in rec.get("read") or []) or "(not recorded)") + ".",
                 "It found:"]
        lines += [f"- [{f['stance']}] {f.get('title') or '?'}: {f.get('how') or ''}" for f in rec.get("finds") or []] or ["(nothing)"]
        lines += [f"Its answer: {rec.get('summary') or '(none)'}",
                  "Look further than it did: search from sides it didn't (other people, other words for the same "
                  "thing, other dates, the other party's records), and read the documents it didn't, above all those "
                  "its answer says it didn't open. Record only documents it didn't find. Your answer (`done`) is the "
                  "answer for the whole check: what it found and what you found, and how far you both looked."]
        return lines

    def context(self) -> str:
        st = self.m.state
        self.doc = (self.doc or "").removeprefix("doc:")
        content = st.documents.get(self.doc)
        if content is None:
            raise ValueError(f"no document {self.doc}")
        layer = st.layer(self.layer) if self.layer else st.primary_layer(content)
        if layer is None or layer.content != content:
            raise ValueError("no such layer of this document")
        why = privscreen.screen(self.m, self.doc)
        if why:
            raise ValueError("this document is held back for possible privilege ("
                             + privscreen.describe(why) + "): it isn't sent to an agent")
        self.layer, text = layer.id, self.m.objects.get_text(layer.text) or ""
        a, b = (int(x) for x in self.chars)
        if not (0 <= a < b <= len(text)) or b - a > 4000:
            raise ValueError("select a passage of the document (at most about a page)")
        self.passage = text[a:b]
        # the document itself and its copies are what's being checked: left out of the searches
        self.known, self.known_text = {self.doc}, {layer.text}
        row = self.fields_row(self.doc)
        self.title = row.get("subject") or row.get("name") or "the document"
        self.e = {}
        lo, hi = max(0, a - 700), min(len(text), b + 700)
        return "\n".join([
            f"The document: {self.title}" + (f", {str(row.get('date'))[:10]}" if row.get("date") else "")
            + (f", from {row['from'][0]}" if row.get("from") else ""),
            "The passage the lawyer selected:", self.passage.strip(),
            "The words around it:", ("…" if lo else "") + text[lo:a] + "[the passage]" + text[b:hi] + ("…" if hi < len(text) else ""),
            *self.earlier(),
            f"Limits: {self.limits.searches} searches, {self.limits.reads} reads, {self.limits.finds} documents found."])

    def read(self, i: str) -> dict:
        out = Job.read(self, i)
        if "error" not in out:
            d = self.docs[i]
            self.read_docs.append({"doc": d.doc, "title": d.row.get("subject") or d.row.get("name")})
        return out

    def begin(self, intro: str) -> str:
        return intro

    @staticmethod
    def _fold(t: str) -> str:
        """Words only, lower case: a reply's "> " and line breaks, and the passage's own punctuation, aside."""
        return " ".join(re.sub(r"\W+", " ", t).lower().split())

    def search(self, query: str) -> dict:
        out = Job.search(self, query)
        head = self._fold(self.passage)[:80]
        for r in out.get("results") or []:
            d = self.docs[r["id"]]
            if d.id not in self.quotes:
                st = self.m.state
                layer = st.primary_layer(st.documents[d.doc]) if d.doc in st.documents else None
                self.quotes[d.id] = bool(head) and layer is not None and head in self._fold(self.m.objects.get_text(layer.text) or "")
            if self.quotes[d.id]:
                r["quotes_it"] = True
        return out

    def tool_defs(self) -> list[dict]:
        defs = tools(self.spec)
        for t in defs:
            if t["name"] == "found":
                t["description"] = ("Record a document that bears on the passage: whether it disagrees, agrees or adds, "
                                    "what it says, and where in it.")
                t["input_schema"] = {"type": "object", "additionalProperties": False, "required": ["id", "stance", "how", "where"],
                                     "properties": {"id": {"type": "string", "description": "a document id from a search"},
                                                    "stance": {"type": "string", "enum": ["disagrees", "agrees", "adds"]},
                                                    "how": {"type": "string", "description": "what it says, in your own words, at most about 20"},
                                                    "where": {"type": "string", "description": "the first words of the part that shows it, exactly as written"}}}
            if t["name"] == "done":
                t["description"] = ("Finish, with the answer: one or two sentences on whether anything says otherwise, and what, "
                                    "in your own words; how far you looked.")
        return defs

    def create(self, client, system, tool_defs, messages):
        """Sonnet, effort high; on a refusal the API runs the request again on its fallback."""
        return client.beta.messages.create(model=self.model, max_tokens=16000, system=system, tools=tool_defs,
                                           output_config={"effort": "high"}, messages=messages,
                                           betas=["server-side-fallback-2026-07-01"], fallbacks="default")

    def call(self, name: str, args: dict) -> dict:
        if name == "found":
            i = str(args.get("id", ""))
            stance = str(args.get("stance", ""))
            if stance not in ("disagrees", "agrees", "adds"):
                return {"error": "stance is disagrees, agrees or adds"}
            if i in self.docs and self.docs[i].doc in self.known:
                return {"error": "that is the passage's own document"}
            if i in self.docs and self.docs[i].doc in getattr(self, "known_found", ()):
                return {"error": "the earlier check found that one already: record only new ones"}
            how = " ".join(str(args.get("how", "")).split())[:240]
            out = Job.call(self, "found", {"id": i, "how": how})
            if "error" not in out:
                self.finds[i] = how                # longer than a map's note: it says what the document says
                self.stance[i], self.where[i] = stance, " ".join(str(args.get("where", "")).split())[:200]
                emit(type="progress", step="stance", id=i, stance=stance)
            return out
        if name == "done":
            summary = " ".join(str(args.get("summary", "")).split())[:1500]
            if not summary:
                return {"error": "say whether anything says otherwise"}
            self.summary = summary
            return {"ok": True}
        return Job.call(self, name, args)

    def place(self, i: str) -> dict:
        """Where in a document found it shows what the agent says: its `where` words, to the end of
        their sentence; else its first hit; else the document."""
        from .docread import locate
        d, st = self.docs[i], self.m.state
        layer = st.primary_layer(st.documents[d.doc]) if d.doc in st.documents else None
        text = self.m.objects.get_text(layer.text) if layer else ""
        at = locate(text, 0, len(text), self.where.get(i, "")) if text and self.where.get(i) else None
        if at:
            end = re.search(r"[.!?](?:\s|$)|\n\s*\n", text[at[1]:at[1] + 400])
            return {"doc": d.doc, "layer": layer.id, "select": {"char": [at[0], at[1] + (end.end() if end else 0)]}}
        if layer and d.hits:
            a, b = d.hits[0]
            return {"doc": d.doc, "layer": layer.id, "select": {"char": [a, b]}}
        return {"doc": d.doc}

    def end(self, state: str) -> dict:
        finds = []
        for i, how in self.finds.items():
            row = self.docs[i].row
            finds.append({"stance": self.stance.get(i, "adds"), "how": how, "loc": self.place(i),
                          "title": row.get("subject") or row.get("name"), "date": str(row.get("date") or "")[:10] or None,
                          **({"quotes_it": True} if self.quotes.get(i) else {})})
        prior = self.prior or {}
        rounds = (prior.get("rounds") or 1) + 1 if prior else 1
        for f in finds:
            f["round"] = rounds
        finds = (prior.get("finds") or []) + finds
        order = {"disagrees": 0, "agrees": 1, "adds": 2}
        finds.sort(key=lambda f: (order.get(f.get("stance"), 2), -(f.get("round") or 1)))    # the newest round first
        # a deeper round that stopped before answering keeps the answer it had
        summary = self.summary or prior.get("summary") or ""
        rec = {"check": self.check, "doc": self.doc, "layer": self.layer, "select": {"char": list(self.chars)},
               "passage": self.passage[:1000], "title": self.title, "state": state, "summary": summary,
               "finds": finds, "searched": (prior.get("searched") or []) + self.searches,
               "read": (prior.get("read") or []) + self.read_docs, "rounds": rounds,
               "model": self.model, "requested_by": self.user,
               "first_at": prior.get("first_at") or prior.get("at"),
               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "cost_usd": round((prior.get("cost_usd") or 0) + self.cost(), 5)}
        if not rec["first_at"]:
            del rec["first_at"]
        p = self.m.workspace / CHECKS / f"{self.check}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
        emit(type="check", **rec)
        return {"state": state, "summary": summary, "cost_usd": rec["cost_usd"], "check": self.check}


def otherwise(m: Matter, doc: str, chars, layer: str | None = None, user: str = "user", deeper: str | None = None) -> dict:
    """Check a passage; with ``deeper`` (a check's id), look further than that check did, and add to it."""
    job = Otherwise(m, "", doc, task="otherwise", doc=doc, layer=layer, chars=tuple(chars), user=user, deeper=deeper)
    return _running(job)


def lookup(m: Matter, entity: str, doc: str | None = None, user: str = "user") -> dict:
    job = Lookup(m, "", entity, task="lookup", entity=entity, doc=doc, user=user)
    return _running(job)


def run(m: Matter, task: str, name: str, room: str, path=None, date: str | None = None,
        until: str | None = None) -> dict:
    if task not in TASKS or TASKS[task].lookup:
        raise ValueError(f"no map task {task!r}: the tasks are {', '.join(t for t in TASKS if not TASKS[t].lookup)}")
    if (task == "near") != bool(date):
        raise ValueError("--date is for the near task, and it needs one")
    job = Job(m, name, room, list(path or []), task=task, date=date, until=until)
    return _running(job)


def _running(job: Job) -> dict:
    """Run a job, ending it (with what it found) on SIGTERM or SIGINT."""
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
