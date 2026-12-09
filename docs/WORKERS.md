# Workers: Small Agents Started From the Map

*Status: a first version, three tasks ([`worker.py`](../src/adhocdocs/worker.py),
[`workers.rs`](../viewer/src/workers.rs), the map's worker UI in
[`shell.js`](../viewer/shell/shell.js)). See [Open questions](#open-questions).*

The viewer can't prompt Claude Code ([OPENCODE.md](OPENCODE.md)), so
everything on an [explore map](EXPLORE.md) beyond walking it goes through
the chat: the user says "explore this", and Claude does it. But some of
what the map asks for is menial: a search, not judgment. A **worker** is a
small, cheap agent (Claude Haiku) that does one such job for one room,
started by a click on the map, while the user carries on walking. What it
finds goes onto the map, where the user and Claude both see it.

A worker fills a room's Documents "…", with one task for each kind of room:

| Room | Task | It looks for | Joined as (from the room / from the document) |
|---|---|---|---|
| a person or an entity | `mentions` | the documents that mention them: not the emails they sent or received, which the room has, but the ones that talk *about* them; filed in [clusters](#clusters) | "mention them" / "mentioned" (the cluster), "in it" / "in" (its documents) |
| a document | `related` | the documents about the same events: the same order, shipment or incident, told from another side (a log entry, a report, a later letter), beyond the document's own thread, which the room has | "same events" |
| a question or an issue | `bears` | the documents that bear on it, whichever way they point | "bears on it" / "bears on" |
| a date on a document's or an issue's timeline | `near` | the documents from around the date: what happened then; filed in [clusters](#clusters) | "near it" / "near" (the cluster), "in it" / "in" (its documents) |
| a name in a document (its entity card) | `lookup` | who or what it is: [a summary and its evidence](#a-name-looked-up-for-its-card), written to the entity list | — |
| an issue (facet) | `suggest` | [what to file under it](#an-issue-what-to-file-under-it), for the user to take or leave | — |
| a passage selected in a document | `otherwise` | [what contradicts it, confirms it, or adds to it](#a-passage-checked-does-anything-say-otherwise) | — |
| a document (its pane) | `outline`, `find` | [its parts, to jump to; the passages that answer a question](#a-document-read-for-the-reader) | — |

Each task has its own prompt and its own context (below); the harness,
the tools, the limits and the privilege screen are the same. The examples
below are a person's room; the others read the same, with their own words
("Let an agent look for documents about the same events as “Proof of
delivery …”").

## Clusters

In a real matter, the documents that mention a person are mostly beside
the point: what the user wants are the ones about the issue that brought
them there. But sometimes they want the person's broader role, to know
who this is. So a person's search files what it finds in **clusters**:

- **One for each focus**: the issues, questions, searches and lists next
  to the person on the map (at most three); with none, the map's subject.
- **One "Other"**, for the rest: who they are and what else they do.

The code, not the model, does most of the sorting. Each focus touches
documents on the map already: a search's hits, a list's rows, the
documents next to an issue or to its entities. A search result that
touches a focus says so (`about: ["f1"]`), and those come first. The
model's job is only to pick from a fixed list (`f1`, `f2`…, `other`),
which is within Haiku's reach; finer groups within Other are Claude's
(below). Each cluster has its own budget: 12 for a focus, 4 for Other.

A cluster is a room (kind `cluster`, "Thomas Kettering · Who signed for
the pallet as TK?"), joined to its person ("mention them"), to its focus
("about") and to its documents ("in it"). It isn't joined to the map's
lobby, which would fill up with every person's clusters. The person's
room doesn't draw its clusters as nodes: its Documents cell is drawn in
groups instead:

```
 Sent and received 17   Who signed for the pallet… 5   Other 4
 ┌──────────────────┐   ┌──────────────────┐           ┌─────────────────┐
 │ Dock 4 check …   │   │ Deposition …     │           │ Fantasy league  │
 └──────────────────┘   └──────────────────┘           └─────────────────┘
 ┌──────────────────┐   ┌──────────────────┐            ...
 │ Proof of deliv…  │   │ Response to dem… │
 └──────────────────┘   └──────────────────┘
 ┌──────────────+14─┐   ┌───────────────+2─┐
 │ LITIGATION HOLD  │┐  │ Pickup order …   │┐     a pile: its top card, and
 └──────────────────┘│┐ └──────────────────┘│┐    the cards under it peeking out
  └──────────────────┘│  └──────────────────┘│
   └──────────────────┘   └──────────────────┘
```

- **A heading** for each group, with its count: clicked, the group's own
  room (a cluster's room, or the "+N more" list of the documents sent and
  received).
- **The first two documents** as boxes, each its own room as ever.
- **The rest as a pile**: the top card drawn whole, the ones under it as
  edges, and a "+N" badge. Clicked, the pile opens to six boxes and a
  smaller pile; clicked again (it still has more), it goes to the
  group's room, like the heading.

The cluster's room is where to go for all of it, and where to ask Claude
to go further. "Explore this" in Other makes Other *this*, and Claude can
split it by topic (`view explore add`) without the worker being asked to
judge what topics are useful. A second look leaves out what earlier looks
filed, and adds to the same clusters.

## Around a date

A date on a room's timeline can be handed to a worker too: select it and
the status line offers "Let an agent look for documents near Feb 24,
2026" (or right-click it, or double-click it). While it works, the date
has a spinning ring. A week in a real matter has hundreds of documents,
so this is where clusters matter most, and where the code does most:

- **The code finds the candidates.** The documents dated within three
  days of the date (or of a range's ends), and those whose text mentions
  a day in that window, from the dates index (`near_docs`): "2/24" is
  read against the document's own date, or, in an undated one, the
  window's year. The worker's `search` looks only among these, and an
  empty query lists them, nearest first, each saying where it mentions
  the day (`mentions`); `read` shows the words around that mention.
- **The clusters:** one for the room whose timeline it is ("This
  document"), one for each issue or question next to it, and Other: what
  else happened then. They are joined to the room ("near it") and drawn
  in its Documents cell as groups headed with the day ("Feb 24 · This
  document", "Feb 24 · Who signed for the pallet as TK?").
- **Several dates at once** (#136): each day is its own job, recorded as
  `work["near:2026-02-24"]`, so a room's timeline can have agents at several
  dates. Right-clicking a date also offers "Let agents look near each of
  the N dates here". The viewer runs four at a time and queues the rest: a
  waiting date has a dashed ring, the status line says "An agent will look
  … when one is free", and the nav counts "3 agents at work, 5 waiting".
  Stop takes a waiting one out of the queue.

Real runs on the corpus, Feb 24 on the receiving discrepancy report (47
candidates): the Dock 4 log, the carrier's POD, the shift roster,
Kettering's emails and deposition filed under the report or the
question; the litigation hold and the carrier's claim letter as Other.
$0.007–0.008 a job.

## A name, looked up for its card

Workers aren't only for maps. A document's entity layer
([ENTITIES.md](ENTITIES.md)) marks names, and hovering one shows a card;
for a suggestion, the card says only what the rules saw ("a possible
person: a role beside it"). The card's **Look it up** button (#135) hands
the name to an agent (task `lookup`, `worker.Lookup`), one name at a time:

- **It adds the name to the entities.** A suggestion the user asks about
  is worth noticing again, so the viewer first adds it, as the user's
  (named as `e` would name it); a known entity is looked up as it is.
- **The agent finds who or what it is.** Its context is the name, its
  other spellings, what the entity list says now, and the words around
  it in the document the user was reading. It searches the matter,
  records with `found` the few documents that show it best (at most
  four), and writes a summary of one or two sentences in its own words,
  saying "appears to" where the documents only suggest. A summary that
  quotes the documents is refused, and the agent writes it again.
- **What it writes:** an `edit-entity` as Claude's, stamped `agent:
  haiku` and `requested_by` the user: the summary, and `see`, a passage
  from each document it found. The entity remembers it (`looked_up`), and
  the card says "described by an agent" and offers **Look it up again**.
  A summary the user wrote stays: the agent's goes in the recap.
- **Busy on the document.** While it works, the name shimmers wherever it
  is in an open document, with a small spinner beside it; the card says
  what the agent is doing. When it's done, the marks flash once and the
  card shows the summary. Lookups have four places of their own beside
  the map's four: dates handed to agents by the dozen don't hold up a name
  the user is waiting on, and several names can be looked up at once.
- **Not the whole document at once.** A button to look up every name in a
  document was left out: one by one, as the user wonders, is what's
  useful, and costs a few cents a name at most.

## A passage, checked: does anything say otherwise?

The question a lawyer asks most of a passage (#135). With text selected in
a document, the status line offers **does anything say otherwise?**, and an
agent searches the rest of the matter for the documents that bear on
whether the passage is so:

- **Claude Sonnet, not Haiku**: it has to work out what the passage claims,
  search from several sides, and judge what it reads (`worker.Otherwise`;
  effort high; 14 turns, 10 searches, 10 reads, 10 documents, 5 minutes).
  On a refusal the API runs the request again on its fallback model.
- **Its context**: the passage, the words around it, and the document's
  title, date and sender. The document itself and its copies are left out
  of the searches; a result that only quotes the passage (a reply with it
  below) is marked `quotes_it`, so it isn't taken for confirmation.
- **What it records**: each document with its stance (*disagrees*,
  *agrees*, *adds*), what it says in the agent's words, and the first words
  of the place in it that shows this, which the code finds in the text, so
  the find opens there. And an answer, in a sentence or two: whether
  anything says otherwise and what, how far it looked, and what it didn't
  read.
- **Where it shows**: the document's side panel, under *Does anything say
  otherwise?*: the passage (click to go to it), the answer, and the
  documents in groups, what says otherwise first. Clicking one opens it
  beside, at the place. While it works, the panel says what it is doing,
  with **stop**.
- **How far it looked**, under the answer: a three-step meter, *a quick
  look*, *a fair look* or *a thorough look*, from the number of searches
  and documents read (under 10, under 18, or more). The counts are beside
  it, and hovering lists the searches. The agent stops when it thinks it
  has enough, and the meter lets the user judge whether it did.
- **Dig deeper**: a button under the meter starts another round
  (`--deeper CHECK`). The new agent is told what the earlier rounds
  searched, read and found, and what their answer said they didn't open.
  It searches from other sides, and it can't record a document that was
  already found. Its finds join the same check, marked *new* and listed
  first in each group. Its answer covers the whole check, and the counts,
  rounds and cost add up. On the sample passage, a second round took the
  check from 4 searches and 9 reads to 13 and 18. It added the carrier's
  delivery receipt, the receiving shift roster (José was acting lead that
  afternoon, which explains "TK"), the MSA's delivery terms and Tom's
  2 Mar email to the carrier. About $0.20 a round.
- **Kept** in `workspace/checks/ID.json` (the passage, its locator, the
  finds with their locators, the answer, who asked, the cost), so it is
  there when the document opens again, and Claude can read it.
- **Real runs** on the sample matter, "Replied: the shipment was never
  received" in Zoë's timeline notes: the receiving discrepancy report (a
  pallet signed for at Dock 4 on 2/24), Dana's call notes and the demand
  letter as saying otherwise; her reply and Kettering's deposition as
  agreeing; Tom's email and counsel's memo as adding. 15–20 seconds,
  $0.09.

## An issue: what to file under it

Issues (facets, docs/GRAPH.md) dim what isn't filed under them, so they
are only as good as their filing. Filing used to mean asking Claude in the
chat. Now, with an issue picked, the issue menu (◇, or `F`) offers
**Suggest what to file under it…**, which opens a pane:

- **One request, not a search loop** ([`suggest.py`](../src/adhocdocs/suggest.py)).
  What can be filed is already short: entities with their summaries, links
  with theirs, notes with the document they're on, tags and bundles. So
  Claude Sonnet reads it all at once, together with the issue's description
  and what is filed under it already, and suggests what bears on it, best
  first, each with why in its own words. It refers to items by short ids
  (`i12`) that the code maps back, so it can't suggest anything that isn't
  there.
- **Two tiers, not a cap.** How many things belong under an issue can't
  be known ahead of time, and a fixed number would hide real ones. So the
  agent sorts each suggestion as *central* (the issue turns on it: the
  clause that governs it, the record that proves or disproves it, the
  person whose act is in question) or *related* (it bears on the issue but
  the issue doesn't turn on it: background, context, what matters more to
  another issue). It is told to choose *related* when in doubt. The pane
  shows the central ones, with **File all N central**. The related ones
  are folded below, one click away. Suggestions kept from before tiers
  count as central.
- **The user decides.** Each suggestion has **File it**, which files it as
  the user's own, like filing by hand, and **Not this**. There is also
  **File all**. What the user turns down is remembered in the viewer and
  sent with **Suggest again** (`--skip`), so it isn't suggested again. What
  is already filed isn't offered.
- **Kept** in `workspace/suggestions/KEY.json`, where KEY is the first 16
  hex digits of the SHA-256 of the issue's name, the same in Python and
  Rust. The pane shows it again when it is opened, and the viewer reads it
  at `/api/suggestions?facet=NAME`.
- **Real runs** on the sample matter, with 15 entities, 7 links, 4 notes
  and 3 tags. Each takes 5–10 seconds and costs about $0.01.
  - Under "notice": the note on Dana's 2 Mar call, Zoë's 9 Mar email
    disputing the invoice, the carrier's delivery, and the people who knew
    of the pallet.
  - Under "damages": the cover-cost note, the bridge purchase, the line
    that was down, and the `cover-damages` tag.
  - Before tiers, it leaned generous: 16 of 38 things for "delivery".
    With tiers, on the demo matter (5 issues, 17 names, 16 links, 5
    notes), central came to 12, 10, 11, 10 and 4, about what a lawyer
    would pick. The padding (the parties, "works for" links, what belongs
    to another issue) went to related. The agent suggests more in all
    once it has somewhere to put loose matches, but those stay folded.
    About $0.015 an issue.

## A document, read for the reader

A long document has two more things an agent can do for whoever is
reading it (#135, [`docread.py`](../src/adhocdocs/docread.py)). Neither
is a search loop: one request sends the document's whole text and the
task, and the answer comes back through a tool (`outline` or `find`).

- **Its outline.** A document of six pages or more (or 12,000 characters)
  offers **Let an agent outline it** at the top of its side panel. The
  outline lists its parts by their own headings ("Rule 37. Failure to
  Make Disclosures…"), or, where it has none (a transcript, an email
  chain), by topic in the agent's words, set in italics so they aren't
  mistaken for the document's. Clicking an entry goes there; the part
  being read is marked as the pane scrolls. It is kept
  (`workspace/outlines/TEXT.json`, by the text, so copies share it), and
  shown whenever the document is opened again; **redo** makes it again.
- **Ask this document.** The box in the pane's head (or `/`) takes a
  question in plain English ("what must a party do before moving to
  compel?"). The answers are highlights, best first, each labelled with
  why it answers in the agent's own words; ] and [ step through them, and
  the side panel says what was asked. Nothing found, the panel says what
  the document says nearby. A new question replaces the last one's
  highlights. `view state` reports the question, and the highlights it
  made are marked `asked`.
- **Placed to the character.** The text goes in numbered blocks of a few
  lines (`⟨12⟩`, with `<page 3>` where pages start). The model names a
  block and the first words of a heading or passage exactly as written,
  and the code finds those words there (or a block or two on, whatever
  the line breaks and hyphens). Words it can't find fall back to the
  block; an outline entry is then the agent's label, not a heading.
- **One prefix, cached.** Every task sends the same tools, system prompt,
  effort and document, in that order, so after the first, a question
  about the same document within a few minutes reads it from the cache:
  the Federal Rules (142 pages, 154k tokens) cost $0.11 to outline and
  $0.017 for a question after it. A document past Haiku's 100k-token
  first price card costs five times as much per token; one over 3
  million characters isn't sent.
- **The pool's places for jobs the user waits on**, as lookups: keyed
  `@doc/DOC/outline` (one at a time for a document) and
  `@doc/DOC/find:N` (a new question doesn't wait for the last; the last
  is stopped).
- **Privilege:** a document the screen holds back isn't sent; a note
  says why.

## What the user sees

1. In a person's room, the Documents cell has a "…" (even when the room
   is explored: its documents are the emails the person sent and received,
   not the ones that talk *about* them). It stays after an agent has
   looked: selecting it then offers **Let an agent look again** *(last
   looked 2026-12-06)*, for when the matter has more documents (#109). What
   the first look found is on the map, and searches leave out what's on the
   map, so a second look finds only what's new; the agent is told it looked
   before, and the status line says *found 2 more* or *found no new
   documents*. The room's count is of every look.
2. Selecting the "…" makes the status line offer both ways on: *Ask Claude
   about this to find more documents, or* **Let an agent look for
   documents that mention Dana Okafor**. The map says "an agent", not
   which model: the user needn't care (#107).
   Two shortcuts (#110): **double-click** the "…" to start one at once,
   or **right-click** it, the room's own card, or a neighbour's node for a
   menu: *Let an agent look for documents that mention …* (or *Stop*, while
   one is at it), and what a click would do. From a neighbour's node it
   starts one for that person without walking there; how it ends is a
   toast, since that room's status line isn't on screen.
3. Clicking the button starts it. The "…" becomes a spinning ring with a
   count of what's been found; the status line says what it's doing
   (*searching Okafor AND pallet*, *reading "Cycle count results"*, *found
   "PO-BMS-26-0112.pdf"*) with **Stop**; the nav says *⟳ an agent at
   work*. The user can walk away: the person's node, wherever it is
   drawn (a neighbour, a chip two steps away), carries a small spinning
   ring, and clicking the nav's count goes back there.
4. What it finds is added to the map as it goes, under the map's lock: each
   document joined to the person ("names them"; from the document's room,
   the person is "named"), with the agent's few words on how as the
   document's note ("— an agent"). New rooms are marked ✦ as anything
   Claude adds.
5. When it's done the status line says *The agent found 6 documents that
   mention Dana Okafor (3 searches)*, and its own summary is the
   tooltip. No price: what agents cost is in the ☰ menu's **Usage of the
   API**, for the whole matter (#108). The room's foot says so for good.

## How it is built

```
 viewer (Rust)                          host process, one per job
 ┌────────────────────────────┐  spawn  ┌──────────────────────────────────────┐
 │ shell.js: "…" → button     ├────────►│ adhoc worker mentions MAP ROOM --path│
 │   worker-start / -stop     │         │  worker.py: Haiku, tools in-process  │
 │ workers.rs: ≤4 jobs,       │◄────────┤  stdout: JSON lines (progress)       │
 │   one per room and task;   │ events  │  map: explore.lock + fresh load      │
 │   SIGTERM to stop          │         │  pane: view socket (as view explore) │
 └────────────────────────────┘         │  audit/log.jsonl: each request       │
                                        └──────────────────────────────────────┘
```

- **On the host, like the viewer's other host tools** (`annotate-as-user`,
  `meta-pane`): the viewer runs `adhoc worker` with the command it was
  given (`--annotate`). The key is the host's ([`keys.py`](../src/adhocdocs/keys.py):
  the launcher's saved key, else `ANTHROPIC_API_KEY`), the one OpenCode's
  gateway uses; it never reaches the container.
- **Prompt caching.** Each turn resends the whole conversation: the
  tools, the instructions and every earlier search's results. The loop
  marks the end of each request for the prompt cache (`worker.cached`), so
  a turn reads everything before it from the cache, at a tenth of the
  price, and pays in full only for its new results. Only the request's
  copy is marked: the mark moves to the new end each turn. On a check on
  the demo matter, round 1 cost $0.085 with the cache against $0.265
  without: 56k of its 80k input tokens came from the cache, and 12 were
  billed in full.
- **Its own tools, nothing else.** A worker has no shell and no files: it
  has four tools that are functions in its own process.
  - `search(query)`: the matter's hybrid search, by words and meaning
    (`Searcher.hybrid`), best first. Plain words rank the results rather
    than all being required, so a search written like a question still
    finds what it means. Under keyword search, where every word had to
    match, the agent's searches failed as it added words to be specific.
    Quoted phrases, AND, OR and NOT keep their keyword meaning. Where the
    matter has no meaning index yet, it is keyword search. The `near` task
    keeps keyword search, nearest the date first. The search leaves out documents
    already joined to the room (and, in a document's room, the document
    itself), and copies of a document already shown (same text). Looking
    for mentions, it also leaves out hits only in email headers (the room
    has those); the other tasks keep them, since a PO number in a subject
    line is just what they look for. It holds
    back documents the privilege screen holds, counting them without even
    a snippet. It shows 15 at most, as `d1`, `d2`… so the
    model can't make up a document.
  - `read(id)`: the words around the hits in one document (2,400
    characters at most).
  - `found(id, how, …)`: record it. For a person, with the cluster it goes
    in (`cluster`: `f1`, `f2`…, or `other`, an enum in the tool's schema),
    each cluster with its own budget. For the other tasks, with whether it
    bears on what the map is about (`bears_on_map`): at most three that
    don't. A minor person's twelve finds were all potluck lists and
    calendar invites before a cap; now Other is the few that say most
    about who they are.
  - `done(summary)`.
- **Context, and only that.** The room: a person's name, addresses and
  Claude's note on them; a document's title, Claude's note and the first
  3,000 characters of its text (what identifies its events, such as a PO
  number, is in the words; a document the privilege screen holds is never
  sent, and the job says why it can't start); a question's or issue's
  words and Claude's note. Also the rooms next to it on the map that aren't
  documents, what the map is about (its title and the note on its start),
  the titles of the rooms the user walked through to get here, and how many
  documents are next to it already. Not the conversation with Claude: the
  map and the path are how the worker learns what the user is after, and
  they are what Claude made the map for.
- **Small and bounded.** Claude Haiku 5.5, effort low; 10 turns, 8
  searches, 8 reads, 12 finds (a person's: 12 a focus, 4 Other, 20 in
  all), 3 minutes. A limit reached is said in the
  tool result, so the model wraps up rather than being cut off. Real runs
  on the corpus: 2–6 searches, 6–15 seconds, 7–30k input tokens, **$0.001–
  0.004 a job**.
- **Not stepping on each other.**
  - Every change to a map, by Claude (`view explore`) or a worker, is made
    under the map's lock on a fresh copy (`explore.lock`), so neither saves
    over the other. A worker applies its finds after each turn.
  - The room records the job (`work.mentions`, `work.related`…: running, done, stopped,
    failed; what was searched, found in all and in the last look, cost).
    The viewer runs one job per room and task (and day, for `near`) at a
    time and at most four at once, queueing the rest in the order they were
    started (`workers.rs`), and `view explore state` lists the work for
    Claude with a note not to redo it.
  - A job that says it's running but started ten minutes ago died (its
    viewer closed) and can be started again.
- **Stop** is SIGTERM: the worker ends its request, keeps what it found,
  and records `stopped`, so it can be started again.
- **Redrawing the map.** After each turn the worker sends the map to the
  pane through the viewer's socket, which the viewer hands it
  (`ADHOC_VIEW_SOCKET`: `adhoc open` puts the socket in the session's run
  dir, not the matter's). A redraw that fails is a bug, or the viewer
  closed mid-job; either way it goes to the log (`run/viewer.log`, where
  the viewer copies a worker's stderr), not to the model or the user.
- **The record.** Each model request is a `model-request` line in the
  matter's audit log (`source: worker`, tokens, room), as the gateway
  records sessions'. The documents it adds carry `by: worker:haiku`.
  The ☰ menu's **Usage of the API** ([`usage.py`](../src/adhocdocs/usage.py),
  `adhoc usage`) totals these: requests, tokens and an estimated cost per
  model, and the OpenCode gateway's requests (counted, not priced: it
  doesn't record tokens yet).

## Why this shape

- **Why not Claude Code or OpenCode?** Neither can be prompted from a click
  (Claude Code by its terms; OpenCode could be, but a whole coding agent
  with a shell for a search job is the waste this is meant to avoid). A
  task this narrow needs only a short loop over our own functions. The
  Messages API with a hand-written loop keeps every tool in our process,
  where the privilege screen and the map's lock already are.
- **Why the host, not the container?** The tools are ours and read the
  matter the way the viewer's host tools do; nothing the model writes runs.
  The worker's only outputs are map edits (through `explore`, which checks
  them) and the pane update.
- **Why not stream finds onto the map one by one?** Each update re-renders
  the pane. A worker applies after each turn instead, and finds tend to come
  in one turn.
- **Why not explore the rooms it adds?** Filling each found document's room
  would add its people and replies, a burst of ✦ the user didn't ask for.
  They are added unexplored, like a room Claude names, and the user (or
  Claude) explores the ones that matter.

## Open questions

- **More tasks.** The same harness fits other search jobs: the people in
  a search's documents (its People cell). A task is a row of `TASKS` in
  [`explore.py`](../src/adhocdocs/explore.py) (its rooms, relation and
  words) and one in `worker.py` (its prompt and context); the viewer
  takes its words from the "…".
- **Clusters for the other tasks.** A document's related documents might
  want them too. A question's own documents are already one focus.
- **Dates the detector misses.** A date the detector doesn't read isn't a
  candidate. Searching the whole matter for the day's words would catch it,
  at the cost of the window's precision.
- **Judgment drift.** Haiku decides which focus a document bears on, or
  whether it bears on the map, from a title and a note; it is sometimes generous (an unrelated supplier's email because the
  person signs it). The cap keeps the cost small, and the note says why each
  is there, so the user can judge. A stronger model at the end, or Claude
  reading the worker's finds, could prune.
- **What Claude is told.** Claude sees the work in `view explore state`. It
  isn't told when a job finishes; the next "explore this" shows it.
- **Prompt caching** doesn't help yet: the system prompt and tools are
  under Haiku's minimum cacheable length, and each job is one short
  conversation.
- **The window.** A worker's events go to the window showing its map. If
  the viewer's window reloads mid-job, the job finishes and updates the map,
  but the "…" doesn't spin until the next update.
