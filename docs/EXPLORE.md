# Exploring a Matter Room by Room

*Status: design only, not built yet ([#97](https://github.com/ellbur/adhocdocs/issues/97)).*

Asked for an overview, Claude today gives one of two things: a long list
(every hit of a search) or a summary that is either too detailed or leaves
things out. Both put the whole matter in front of a new user at once.
[Clusters](PAGES.md) (#94) help by grouping a list. This document goes
further: start from a few **anchors** and let the user move outward one
step at a time, seeing only what is next to where they stand.

The model is a room-based adventure game. A document, an entity, an issue or
a date is a **room**. Standing in one, the user sees its **exits**: the
rooms directly connected to it. Clicking an exit moves there. Nothing
further away is shown until the user goes toward it. Unlike a game, the user
starts with several rooms to choose from, not one.

## What the user sees

An **explore pane** shows one room at a time:

```
◀ back   Rita Ames · person                              (room 3 of the 9 visited)
───────────────────────────────────────────────────────────────────────────────
Dock supervisor at Bellwether. Signed the delivery receipt on Mar 2.   — Claude

Documents (4)     Delivery receipt BMS-26-0112 · Email: "pallet in quarantine" · +2
Issues            delivery · notice
People and firms  Bellwether (works for) · Thomas Kettering (emailed, 9 times)
Dates             Mar 2, 2026: signed for the pallet · Mar 9: past-due reply

             [Copy: "Tell me more about Rita Ames"]
```

- **The first room is a lobby:** the anchors Claude picked, each with a
  line on why to start there. Documents make good anchors because seeing
  that a document is in the matter takes no analysis.
- **Exits are grouped by kind** (documents, issues, people and firms,
  dates), with only the first few of each shown and a count for the rest.
- **Moving** replaces the room. Back goes to the previous room, and a
  breadcrumb of visited rooms stays at the top, so the user can't get lost.
- **A document room** opens the document beside the pane (the explore pane
  acts as a list with a linked preview), and its exits are the entities,
  issues and dates it supports.
- **The frontier.** Rooms Claude hasn't prepared yet are shown as exits
  but are marked as unexplored. Entering one shows its exits from the graph
  alone (no description) and a suggestion to copy: "Let's explore
  Bellwether".

## Where the rooms come from

Everything needed is already recorded ([GRAPH.md](GRAPH.md)):

| Room | Its exits |
|---|---|
| entity | its links (each other entity and the link's date), its `see` documents, the facets it is filed under, the documents that mention it (derived, marked as such) |
| document | the entities and links whose `see` rests on it (`graph evidence`), its dates (DATES.md), its thread and family (METADOCS.md) |
| issue (facet) | the entities, links, notes and tags filed under it |
| date or event | events of kind `event`, and dated links, on that day; the documents dated then |

So a room needs no new data model. It is `graph show REF` with the edges
grouped by the kind of the node at the other end. Derived edges
(mentions, co-mentions) stay dashed and labelled "a lead, not a relation",
as in the diagram.

## How it is built

Two constraints shape this:

1. **Claude's panes are static HTML with no scripts** (VIEWER.md,
   "No content scripts"). Interactivity is the viewer's own code acting on
   declarative attributes.
2. **The viewer can't send prompts to Claude Code**
   ([OPENCODE.md](OPENCODE.md)). So "Let's explore this" is a suggestion
   the user copies and pastes, as on the overview, not a button that asks
   Claude. Claude learns where the user is from `view state`.

The proposal:

- **`view explore ANCHOR… [--depth 2] [--note REF "…"]`** writes a static
  bundle. It has one `<section data-room="ID">` per room within `--depth`
  steps of the anchors, plus a lobby. Each room holds its exits as
  `<a href="#room-ID">` and its documents as `loc:` links. `--note` attaches
  Claude's description of a room, attributed to Claude. The anchors and
  notes can also come from a JSON file, for many at once.
- **One new viewer behaviour:** in a pane whose body has `data-rooms`, only
  the section matching the current room is shown. An in-page link to
  another room switches to it and pushes it onto the pane's own history,
  instead of scrolling. That is a few lines in the web pane's click
  handler (shell.js), beside the existing `#` handling.
- **`view state`** reports the pane's `room` and `visited`, so when the
  user pastes "tell me more about this", Claude knows which room is meant.
  Claude can then run `view explore` again from that room with a deeper
  `--depth` and new notes, and the pane keeps its history.
- **Rooms past the depth** are written as stubs: the room's name and its
  exits from the graph (one more step, without descriptions), marked
  unexplored, with the suggestion to copy.

Precomputing a depth-2 neighbourhood keeps moving instant without a round
trip to the container. It also stays small, because each room shows only
the first few exits of each kind.

## Cooperation

What makes it cooperative rather than a graph browser:

- **Claude chooses the anchors and writes the descriptions.** The graph
  supplies the exits and the user chooses the path.
- **The user's path is a signal.** `view state` gives Claude the visited
  rooms in order, so "summarize what I've looked at" or "what did I miss
  near here?" has an answer.
- **Rooms can be kept.** "Save this as a page" turns the visited rooms into
  a literate page (PAGES.md), one section per room, with clusters (#94) for
  each room's documents. Claude's descriptions become prose that can quote.

## Open questions

- **Dates as rooms.** A day is a natural room for a chronology, but most
  days have nothing on them. Perhaps only days with an event entity or a
  dated link become rooms, and documents dated then are their exits.
- **Ranking exits.** Which three documents to show first in a room with
  forty: by how many links rest on them, by date, or by Claude's choice
  (`--note` order)?
- **Building it into the viewer instead.** A built-in pane fed by a host
  endpoint (like the overview, `overview.rs`) would let any room be entered
  without Claude preparing it. But the graph is built in Python
  (`graph.py`), and duplicating it in Rust is a lot of code. The static
  bundle reuses `graph.py` as is, so start there.
- **Relation to the relationship diagram** (`view graph`). The diagram
  shows everything at once and the explore pane shows one room. A
  "show this room as a diagram" link could connect them.

## First steps

1. The `data-rooms` behaviour in the web pane, and `room` in `view state`.
2. `view explore` writing rooms from `graph.load` with entity and document
   rooms only (issues and dates after).
3. A screenshot scenario: Claude picks three anchors in the sample matter,
   and the user walks from a delivery receipt to Rita Ames to Bellwether.
