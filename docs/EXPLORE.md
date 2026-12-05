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

```
◀ back  start   The missing pallet › Dana Okafor › Zoë Müller         ✦ 3 new here
PERSON
Zoë Müller
zoe.muller@bellwethermarine.example · 22 sent, 47 received
│ Bellwether's accounts-payable lead. She first wrote that the pallet was
│ never received (Mar 9), and kept saying so.                      — Claude
Documents 16
  sent RE: Proof of delivery — PRO 0047-2219-6 / INV-2026/0347   email · 2026-03-17 · …
  sent RE: INV-2026/0347 past due                                email · 2026-03-09 · …
  ▸ 11 more
People 8
  emailed ×7 Dana Okafor → 24                                    dana.okafor@… · 19 sent
  emailed ×7 Ivy Castellano ✦                                    icastellano@… · 7 sent
  ▸ 3 more
Open questions 1
  she never says Who at Bellwether signed for the pallet? ✦
(Ask Claude to look further from here)
▸ Elsewhere on the map: 2 explored rooms, 32 not explored yet
```

- **One room at a time.** Moving replaces the room. Back, *start* and a
  breadcrumb keep the path, so the user can't get lost.
- **Exits are grouped by kind**, the first five of each shown, one line
  each. A document exit opens the document beside the pane when its row is
  selected (the pane is a list with a linked preview), and moves into the
  document's room when its title is clicked.
- **Explored and unexplored.** A room whose exits haven't been filled can
  still be entered: it shows what it is and what the map already joins it
  to, marked *not explored yet*, with a button that copies "Explore this:
  …" for Claude. That is exactly the place to say "explore this".
- **What's new** after Claude adds rooms is marked ✦ until visited, and
  the nav counts what is new *here*, so the answer to "explore this" is
  visible where the user is standing.

## Keeping it uncrowded

A map grows with every "explore this", so what the user sees has to depend
on where they stand, not on how big the map is:

- **The room's own exits** are shown, five of each kind. The rest are
  folded behind "N more". Each exit is one line: its details are cut off,
  not wrapped.
- **Rooms two steps away** aren't listed. Each exit only says how many
  rooms lie beyond it (→ 24).
- **Everything further** is one folded line at the bottom, "Elsewhere on
  the map: 2 explored rooms, 32 not explored yet", which opens to the
  explored ones by name (the unexplored ones are only counted).
- **The path** shows the last four steps, with the earlier ones as "…".
- **Order:** rooms Claude explored or described come first, then exits
  that touch the map already (an email between two people on it before one
  about the coffee machine), then the matter's own order.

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
   ([OPENCODE.md](OPENCODE.md)). The user types "explore this" (or presses
   a button that copies it), and the viewer's part is to make *this*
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
  room, every room rendered around itself as described above. Exits are
  `<a href="#room-ID">`, documents are rows with a `data-locator`, and
  copy-for-Claude buttons carry `data-ask`.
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

- **Dates as rooms.** Most days have nothing on them. Perhaps only days
  with an event entity or a dated link become rooms.
- **Saving a walk as a page**: the visited rooms as a literate page, one
  section per room, with clusters (PAGES.md) for each room's documents.
- **Several maps in one lobby.** Maps are cheap files (`view explore ls`),
  but the viewer opens one at a time.
- **A screenshot scenario** for the docs.
- **The relationship diagram** (`view graph`): "show this room as a
  diagram" could link them.
