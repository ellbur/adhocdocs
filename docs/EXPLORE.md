# Exploring a Matter Room by Room

*Status: design only, not built yet ([#97](https://github.com/ellbur/adhocdocs/issues/97)).*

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
4. Claude reads `view state`, which says what *this* is: the room the user
   is in, the exit they selected, and the path that led there.
5. Claude decides what would be useful next, which may take a search, a
   read or a graph query, and **adds rooms to the same map**: a description
   of where the user is, new exits, new rooms behind them. The pane updates
   in place, and the user carries on from where they were.

The user decides where to go, and Claude decides what is worth showing there.
Neither has to do the other's work: Claude doesn't map the matter in
advance, and the user doesn't have to know what to ask for.

## What the user sees

```
◀ back   Lobby › Delivery receipt › Rita Ames                            ✦ 2 new
───────────────────────────────────────────────────────────────────────────────
Rita Ames · person
Dock supervisor at Bellwether. Signed the delivery receipt on Mar 2.  — Claude

Documents (4)     Delivery receipt BMS-26-0112 · Email: "pallet in quarantine" · +2
Issues            delivery · notice
People and firms  Bellwether (works for) · ✦ Thomas Kettering (emailed, 9 times)
Dates             Mar 2, 2026: signed for the pallet · ✦ Mar 9: past-due reply
Not explored yet  Harrowgate Logistics · "forklift"

             Ask Claude to "explore this", or pick an exit first.
```

- **One room at a time.** Moving replaces the room. Back and a breadcrumb
  keep the path, so the user can't get lost.
- **Exits are grouped by kind**, with the first few of each shown and a count
  for the rest. A document exit opens the document beside the pane (the pane
  acts as a list with a linked preview).
- **Explored and unexplored.** An exit Claude has made into a room shows
  its description when entered. One it hasn't is still enterable: the room
  shows its name and what the graph knows of it (its links, the documents
  naming it), marked *not explored yet*. That is exactly the place to say
  "explore this".
- **What's new** after Claude adds rooms is marked ✦ until visited, so the
  answer to "explore this" is visible where the user is standing.

## Rooms aren't only graph nodes

Many rooms are things the graph already has ([GRAPH.md](GRAPH.md)):
entities, documents, issues (facets) and dated events, with exits from
links, `see` evidence, filings and mentions. Derived exits (mentions,
co-mentions) stay marked "a lead, not a relation". But Claude can add any
room that helps:

- **a search**: "Emails that mention the forklift", whose exits are its
  documents (folded, like a cluster);
- **a cluster** of documents with Claude's description (#94);
- **a question or a gap**: "Who authorised the return? Nothing says",
  with exits to the documents that come closest;
- **a page** Claude wrote, with exits to what it cites.

Every room says who made it and from what, like everything else Claude
records. Its documents are locators, so every exit opens real words.

## How it is built

Constraints:

1. **Claude's panes are static HTML with no scripts** (VIEWER.md, "No
   content scripts"). Interactivity is the viewer's own code acting on
   declarative attributes.
2. **The viewer can't send prompts to Claude Code**
   ([OPENCODE.md](OPENCODE.md)). The user types "explore this", and the
   viewer's part is to make *this* unambiguous through `view state`.

The pieces:

- **A map file** in the workspace, `explore/NAME.map.jsonl`: one line per
  room (its id, kind, what it refers to: an entity, a locator, a query, a
  list), Claude's description, its exits, who added it and when. The file
  is what makes it *the same display* across turns: Claude can read it,
  add to it, and show it again. It is versioned and synced like a list.
  The map can be edited without the viewer, and a closed pane can be
  reopened.
- **`explore` commands for Claude:**

  ```
  explore new NAME ANCHOR… [--note ANCHOR "…"]   a map with a lobby; opens it
  explore add NAME ROOM [--from ROOM] [--note "…"] [--query Q | --list F]
                                                  a room (and the exit to it)
  explore exits NAME ROOM [--graph]               fill a room's exits from the graph
  explore show NAME [--pane P]                    render it into the pane again
  explore state NAME                              rooms, what's new, the user's path
  ```

  `add` and `exits` re-render into the pane already showing the map, so the
  update appears in place. Claude doesn't pass `--pane` each time.
- **The rendering** is static HTML: one `<section data-room="ID">` per room
  Claude has made, and a stub for every unexplored exit with its graph
  facts. Exits are `<a href="#room-ID">`, and documents are `loc:` links.
- **One new viewer behaviour.** In a pane whose body has `data-rooms`, only
  the current room is shown. A link to another room switches to it and
  pushes it onto the pane's history instead of scrolling. When the pane's
  content is replaced (Claude added rooms), it **keeps the current room and
  history**, so an update never throws the user back to the lobby. A small
  addition to the web pane's click handler and content replacement
  (shell.js).
- **`view state`** reports the pane's `map`, `room`, the exit selected (if
  any), and `path`, the rooms visited in order. That is how Claude knows what
  "this" means: the selected exit if there is one, else the room the user
  is in.

## Cooperation

- **The path is a signal.** Claude sees where the user went, not only where
  they are, so "summarize what I've looked at" or "what did I miss near
  here?" has an answer.
- **Claude can suggest without taking over.** Adding rooms never moves the
  user. Claude can mark one as worth a look (✦), and the user decides
  whether to go.
- **A walk can be kept.** "Save this as a page" turns the visited rooms
  into a literate page (PAGES.md), one section per room, with clusters for
  each room's documents, and Claude's descriptions become prose that can
  quote.

## Open questions

- **How much Claude adds per "explore this".** One room with a good
  description, or that room plus a first ring of rooms behind its exits?
  Probably the room and its exits ranked, with descriptions only where
  Claude had something to say.
- **Dates as rooms.** Most days have nothing on them. Perhaps only days
  with an event entity or a dated link become rooms.
- **Ranking exits.** Which three documents to show first in a room with
  forty: Claude's order where it chose, else by how much rests on them.
- **Several maps.** One per question ("the delivery", "damages"), or one
  per matter that keeps growing? Files make several cheap, and the lobby
  could list them.
- **Relation to the relationship diagram** (`view graph`): "show this room
  as a diagram" could link them.

## First steps

1. The `data-rooms` behaviour in the web pane (room switching, history kept
   across content replacement), and `room`/`path` in `view state`.
2. The map file, `explore new`, `add` and `show`, with entity and document
   rooms and their graph exits.
3. Search and cluster rooms.
4. A screenshot scenario: Claude opens a lobby on the sample matter. The
   user walks from a delivery receipt to Rita Ames, says "explore this",
   and Bellwether and two emails appear as new exits.
