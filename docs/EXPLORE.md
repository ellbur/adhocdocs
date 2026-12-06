# Exploring a Matter Room by Room

*Status: a first version is built ([#97](https://github.com/ellbur/adhocdocs/issues/97)): maps in
[`explore.py`](../src/adhocdocs/explore.py), `view explore`, and the
viewer's one-room-at-a-time panes ([`shell.js`](../viewer/shell/shell.js)).
See [Not built yet](#not-built-yet).*

Asked for an overview, Claude today gives one of two things: a long list
(every hit of a search) or a summary that is either too detailed or leaves
things out. Either way Claude has to decide everything up front, and the
user gets the whole matter at once. [Clusters](PAGES.md) (#94) help by
grouping a list. This document goes further: Claude starts with a few
**anchors**, and the matter is opened up one step at a time, *where the user
asks to go*.

The model is a room-based adventure game. A document, an entity, an issue, a
date, or anything else Claude finds worth standing in is a **room**. Standing
in one, the user sees its **exits**: the rooms next to it. Nothing further
away is shown. Unlike a game, the map isn't drawn in advance. It grows as the
user points somewhere and says "explore this", and Claude adds rooms there.

## The idea in one exchange

1. The user asks for an overview. Claude opens an **explore pane** with a
   lobby of three or four anchors, each a line on why to start there. Little
   work up front.
2. The user walks in: clicks an anchor, looks at its exits, clicks one.
3. Somewhere interesting they type "explore this" in Claude's prompt (or
   "what else is near here?", "who was this person dealing with?").
4. Claude reads `view explore state`, which says what *this* is: the room
   the user is in, its exits, and the path that led there.
5. Claude decides what would be useful next, which may take a search, a
   read or a graph query, and **adds rooms to the same map**: a description
   of where the user is, new exits, new rooms behind them. The pane updates
   in place, and the user carries on from where they were.

The user decides where to go, and Claude decides what is worth showing there.
Neither has to do the other's work: Claude doesn't map the matter in
advance, and the user doesn't have to know what to ask for.

## What the user sees

Each room is drawn as a small graph on a grid of labelled cells:

```
                                  TOPICS [◀ The missing pallet] [Search: "never received"]…
                                                  │                        │ found by
                                                  └───────────┬────────────┘
  PEOPLE                                                      │                    DOCUMENTS
…[Zoë Müller        ] to ─┐                     ┌──────────────────────┐   ┌─ attachment [pod-TCF-889104.pdf]
                          ├─────────────────────┤ DOCUMENT             ├───┼─ quoted     [INV-2026/0347 past due]…
 [Dana Okafor       ] from┘                     │ Proof of delivery —  │   ├─ reply      [Proof of delivery — …]
                                                │ Harrowgate's proof … │   └─ replied to [INV-2026/0347 past due]
                                                └──────────────────────┘
                          Ask Claude about this to explore further
```

- **The room is the focus**, in the middle with a thick accent border. Click
  it for its whole title and Claude's note.
- **Its neighbours sit in cells by kind**: people, documents, topics
  (searches, issues, lists, the map's start) and questions. Their usual
  places are people left, documents right, topics above and questions
  below, but a room is turned or mirrored so that the room the user came
  from is on the side they came from (of the turns that do it, the one
  that moves fewest cells): walking right, the room left behind is on the
  left. Colour, not place, is what always says a node's kind. The cell
  says what a node is, so a node needs only its title and one short line (a
  document's date, a person's address). Details are in the tooltip.
- **Edges are right-angled** and only join a neighbour to the room. The
  relation is a small tag on the node's border, read from this room:
  in an email's room the sender is "from"; in the sender's room the email
  is "sent". Replies and attachments are spelled out, not shown as "RE:".
- **Where the user came from** stays visible as a neighbour, marked ◀ with
  a dotted outline.
- **Earlier rooms two steps away** are small chips: a short title, coloured
  by kind, dotted, joined by a thin dashed edge to the neighbour that leads
  to them. Only rooms on the user's recent path, at most four, two per
  neighbour. A chip's place says nothing about its kind (the colour does):
  the viewer puts it in the free space nearest its neighbour, inside the
  drawing if it can (the empty corners beside the Topics row) and without
  its edge crossing a node, and grows the drawing only when there is no
  room. So after two steps the start is still in sight.
- **A dashed node** hasn't been explored yet. Entering it shows what it is.
- **A "…" node** in a cell stands for more of that cell than the map has:
  the room isn't explored yet (nothing has been looked for), or the matter
  had more than were taken. Click it to select it, and "explore this" means
  *more of these here*: `view explore state` reports it under `this`, and
  `view explore more NAME ROOM documents` takes the next ones. Questions
  have no "…": they are Claude's to think of.
- **Dates** are a cell under everything else, drawn as a little timeline
  rather than nodes: for a document, its own date (the taller blue tick)
  and the dates written in it; a range or a month is a bar, and several
  mentions of one day make a taller tick. The axis breaks (⫽, with how
  long was left out) at gaps much wider than the usual spacing, into at
  most four pieces, each with its own scale and a width for how many dates
  it holds: a 2019 contract beside a week of March emails is a sliver, a
  break, and the week spread out. Click one to see its words in
  the document beside the map; it is then *this*, and Claude is pointed at
  `analyze around DAY`. People have no timeline (their dates are their
  documents'). An issue's dates are Claude's to find (`view explore date`),
  so until it has, its dates cell is a "…".
- **A faint line at the foot** says how to go further: ask Claude about
  *this*. There is no button to copy a prompt: *this* is the room.
- **Workers** ([WORKERS.md](WORKERS.md)): the Documents "…" can also be
  handed to an agent (Claude Haiku), which looks while the user walks on:
  in a person's room for the documents that mention them, in a
  document's for the documents about the same events, in a question's or
  an issue's for the documents that bear on it. Its "…" spins and
  counts, its room's node carries a ring wherever it's drawn, and what it
  finds is joined to the room as it goes.
- **Clusters**: a person's search files what it finds by what it bears on:
  one group for each issue, question, search or list next to them, and
  one Other. The person's Documents cell draws each group under a
  heading, two boxes and then a pile that opens when clicked; a heading,
  or a pile still left after opening, goes to the cluster's own room
  ([WORKERS.md](WORKERS.md#clusters)). A date on a timeline can be handed
  to an agent the same way, for what happened around it
  ([WORKERS.md](WORKERS.md#around-a-date)).
- **A document's room** opens the document in the pane beside the map (or
  above it, in a tall window). Clicking the room in the middle shows it
  again, after the user has moved on in that pane or closed it.
- **Explore from a document**: the document view's **Explore** button
  opens a map that starts from it, `from-NAME`, at its room, in a tab of
  its own; the next time, the same map (#134).
- **A room in a new tab**: right-click a room (the one in the middle, a
  neighbour, or a group's heading) for **Open in a new tab**, or
  Ctrl-click it (⌘ on a Mac). The new tab has a new map: a copy of this
  one, every room Claude and the agents added, whose lobby leads only to
  that room and which is titled for it. The two maps go their own ways
  from there; an agent at work stays with the old one (#131).
- **What's new** after Claude adds rooms is marked ✦ until visited, and the
  nav counts what is new *here*.
- **Moving is animated** (a third of a second; none if the system asks for
  less motion): a room drawn in both rooms (the two rooms themselves, a
  shared neighbour, a chip that becomes a node) glides from its old place
  and size to its new one, the old drawing slides away the way the user
  came and fades, and the rest comes in from the way they are going.
- The drawing is laid out at a fixed size and scaled down to the pane.

## Keeping it uncrowded

A map grows with every "explore this", so what the user sees depends on
where they stand, not on how big the map is:

- **Only the room's own neighbours** are nodes, at most four on each side
  and two above and below. More become one "+N more" node that opens the
  whole cell as a grid. Back from the grid is the room as it was, turned
  the same way, with the same room marked ◀.
- **Rooms two steps away** are not drawn, and there are no edges between
  neighbours. Stepping to a neighbour shows its own.
- **What isn't on the map yet** is one "…" per cell at most, never a count
  of rooms.
- **The path** shows the last four steps, with the earlier ones as "…".
- **Order:** rooms Claude explored or described come first, then exits
  that touch the map already, then the matter's own order.

## Rooms aren't only graph nodes

Many rooms are things the graph already has ([GRAPH.md](GRAPH.md)):
entities, documents and issues (facets), with exits from links, `see`
evidence and filings; and people come from the email headers even before
anyone is on the entity list. A mention is labelled as one ("names it ×3"),
not as a relation. But Claude can add any room that helps:

- **a search**: "Emails that mention the forklift", whose exits are its
  documents;
- **a list**, such as a key set or the documents behind a cluster (#94);
- **a question or a gap**: "Who authorised the return? Nothing says",
  joined (`view explore join`) to the documents that come closest.

Every room says who made it and from what, like everything else Claude
records. Its documents are locators, so every exit opens real words.

## How it is built

Constraints:

1. **Claude's panes are static HTML with no scripts** (VIEWER.md, "No
   content scripts"). Interactivity is the viewer's own code acting on
   declarative attributes.
2. **The viewer can't send prompts to Claude Code**
   ([OPENCODE.md](OPENCODE.md)). The user types "explore this", and the
   viewer's part is to make *this*
   unambiguous through `view state`.

The pieces:

- **A map file** in the workspace, `explore/NAME.map.jsonl`: a header, then
  one line per room (its id, kind, what it refers to, title, Claude's
  description, its exits with their relations and who made them, whether
  it has been explored). The file is what makes it *the same display*
  across turns: Claude reads it, adds to it and shows it again.
- **`view explore` for Claude:**

  ```
  view explore new NAME A B C --title "…" --note "…" --about A "…"
  view explore state NAME                    where the user is: the room, its exits, the path
  view explore add NAME REF --from ROOM --rel "…" --note "…" [--no-graph]
  view explore more NAME ROOM CELL           the next people, documents or topics from the matter
  view explore date NAME ROOM DAY --note "…" a date on a document's or issue's timeline
  view explore join NAME ROOM ROOM --rel "…"
  view explore go NAME ROOM                  take the user there (when they ask)
  view explore show NAME | ls
  ```

  REF is an entity, a document, an email address, `issue:NAME`,
  `search:QUERY`, `list:FILE` or `question:TEXT`, or a room the map already
  has. `new` and `add` fill a room's exits from the matter, at most 24,
  each new neighbour an unexplored room: an entity's links, evidence,
  issues, addresses and the documents naming it; a document's people (from
  its headers), the entities resting on it, its replies, attachments and
  versions; a person's emails and correspondents; an issue's entities; a
  search's or list's documents. Each change is shown again in the pane
  already showing the map.
- **The rendering** is static HTML: one `<section data-room="ID">` per
  room, with each neighbour's node (`<a class="gn" href="#room-ID"
  data-cell data-rel>`), its "…" and its timeline written by `explore.py`.
  The viewer lays them out (`layoutRoom`), since only it knows the way the
  user came. Each room carries its neighbours (`data-adj`), and the
  viewer draws the chips for earlier rooms, since only it knows the path.
- **The viewer** shows only the current room of a pane with `data-rooms`.
  A link to another room switches to it with history instead of scrolling.
  When the content is replaced (Claude added rooms) the pane **keeps the
  current room and the path**, and marks the rooms that came with the
  update. `view state` reports `explore`: the map, the room (its title,
  kind and what it refers to), the path and what's new.

## Cooperation

- **The path is a signal.** Claude sees where the user went, not only where
  they are, so "summarize what I've looked at" or "what did I miss near
  here?" has an answer.
- **Claude can suggest without taking over.** Adding rooms never moves the
  user: what Claude added is marked ✦ and the user decides whether to go.
  `view explore go` moves them only when they ask to be taken somewhere.

## Not built yet

- **Dates as rooms.** Dates are a cell of a document's or issue's room,
  not rooms of their own. A day with an event entity or a dated link might
  become one.
- **Saving a walk as a page**: the visited rooms as a literate page, one
  section per room, with clusters (PAGES.md) for each room's documents.
- **Several maps in one lobby.** Maps are cheap files (`view explore ls`),
  but the viewer opens one at a time.
- **A screenshot scenario** for the docs.
- **The room's own page in the side pane.** Clicking the centre expands it
  in place. An issue or a question could instead show its whole text in
  the pane beside the map, as a document's room shows the document.
- **Resizing nodes** by dragging.
- **The relationship diagram** (`view graph`): "show this room as a
  diagram" could link them.
