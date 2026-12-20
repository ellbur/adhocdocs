# adhocdocs

Tools for interfacing an AI coding agent with evidentiary documents.

**This software is a proof of concept and is not intended or suitable for production use.**

The idea:

1. The most flexible and powerful solution puts a coding agent in charge; but
2. A coding agent can delete files, misquote documents, comingle client matters, and do other undesirable things; so
3. We enforce a **separation between a ground truth and the coding agent's environment**.

The real work is in the interface: giving the agent tools for presenting data that leave freedom for unexpected situations while remaining verifiable.

The result is maximum **flexibility and power** while ensuring that final work product is **grounded in a pipeline that does not depend on AI**.

<table>
<tr>
<td width="33%" valign="top"><a href="docs/screenshots/entities.png"><img src="docs/screenshots/thumbs/entities.png" alt="Entity hover card"></a><br><b>Entities</b> · hover a name</td>
<td width="33%" valign="top"><a href="docs/screenshots/dates.png"><img src="docs/screenshots/thumbs/dates.png" alt="Date card"></a><br><b>Dates</b> · what came before and after</td>
<td width="33%" valign="top"><a href="docs/screenshots/evidence.png"><img src="docs/screenshots/thumbs/evidence.png" alt="Highlights and evidence panel"></a><br><b>Evidence</b> · what a passage supports</td>
</tr>
<tr>
<td valign="top"><a href="docs/screenshots/pages.png"><img src="docs/screenshots/thumbs/pages.png" alt="A chronology page with quotations"></a><br><b>Pages</b> · quotes that are references</td>
<td valign="top"><a href="docs/screenshots/timeline.png"><img src="docs/screenshots/thumbs/timeline.png" alt="Timeline in lanes"></a><br><b>Chronologies</b> · timelines in lanes</td>
<td valign="top"><a href="docs/screenshots/graph.png"><img src="docs/screenshots/thumbs/graph.png" alt="Relationship graph"></a><br><b>Relationships</b> · links and their evidence</td>
</tr>
<tr>
<td valign="top"><a href="docs/screenshots/trace.png"><img src="docs/screenshots/thumbs/trace.png" alt="Tracing a fact"></a><br><b>Traces</b> · who knew, and how</td>
<td valign="top"><a href="docs/screenshots/disputes.png"><img src="docs/screenshots/thumbs/disputes.png" alt="Dispute view"></a><br><b>Disputes</b> · who says which side</td>
<td valign="top"><a href="docs/screenshots/threads.png"><img src="docs/screenshots/thumbs/threads.png" alt="Email thread"></a><br><b>Threads</b> · replies, copies, versions</td>
</tr>
<tr>
<td valign="top"><a href="docs/screenshots/scans.jpg"><img src="docs/screenshots/thumbs/scans.png" alt="OCR'd scan with a highlight"></a><br><b>Scans</b> · OCR, quoted to the page</td>
<td valign="top"><a href="docs/screenshots/spreadsheets.png"><img src="docs/screenshots/thumbs/spreadsheets.png" alt="Spreadsheet grid with a highlighted row"></a><br><b>Spreadsheets</b> · cells as citations</td>
<td valign="top"><a href="docs/screenshots/tags.png"><img src="docs/screenshots/thumbs/tags.png" alt="Tag palette"></a><br><b>Tags</b> · hotkeys for review</td>
</tr>
<tr>
<td valign="top"><a href="docs/screenshots/explore-room.png"><img src="docs/screenshots/thumbs/explore-room.png" alt="An explore map standing in an email's room: its sender and recipient, its attachment and replies, and its dates"></a><br><b>Explore maps</b> · a document's room</td>
<td valign="top"><a href="docs/screenshots/explore-person.png"><img src="docs/screenshots/thumbs/explore-person.png" alt="An explore map standing in a person's room: who he wrote to, what he sent and received, and Claude's note on him"></a><br><b>People</b> · who they dealt with</td>
<td valign="top"><a href="docs/screenshots/explore-claude.png"><img src="docs/screenshots/thumbs/explore-claude.png" alt="An explore map after Claude explored a room: a report joined to it and a new room, the camera notes, marked new"></a><br><b>Explore this</b> · Claude adds rooms</td>
</tr>
</table>

<table>
<tr>
<td width="50%" valign="top"><a href="https://ellbur.github.io/adhocdocs/#chronology-dates"><img src="https://ellbur.github.io/adhocdocs/chronology-dates.gif" alt="Claude Code beside the viewer: asked to show a chronology it wrote as a timeline, Claude opens it; clicking an event opens the email it rests on, and hovering a date there shows the chronology's events around it" width="100%"></a><br><i>Chronological linking between documents.</i></td>
<td width="50%" valign="top"><a href="https://ellbur.github.io/adhocdocs/#explore-map"><img src="https://ellbur.github.io/adhocdocs/explore-map.gif" alt="Claude Code beside the viewer: asked for a map of the missing pallet dispute, Claude opens an explore map with three places to start; the user steps into the proof of delivery and its attached receipt, signed TK, and asks Claude to explore it; Claude adds the receiving report and the Dock 4 camera notes, which show who really signed" width="100%"></a><br><i>Exploring a matter room by room: Claude adds rooms where you stand.</i></td>
</tr>
</table>

## Under the Hood: Building Verifiable Outputs

The trick to building verifiable outputs is giving the LLM tools to make results that are correct by construction.

Existing legal-AI tools often miss this aspect. The underlying models are already vastly more powerful than we've learned to use effectively. The part that's missing is a trusted interface between the model and the data.

For example, take adhocdoc's "pages". These may be memos or chronologies that embed quotations from referenced documents. The LLM writes in a syntax that references rather than hand-types quotations, ensuring they are correct and checkable:

````markdown
**Mar 2, 2026.** Kettering asks the carrier to take the pallet back: :q{#cage}

```refs
{"id": "cage", "doc": "sha256:9f2c…", "layer": "sha256:41ab…", "select": {"char": [412, 489]}, "quote": {"exact": "No PO, no packing list, so it has been in our quarantine cage. We can't receive it.", …}}
```
````

When the page is displayed to the user, the quotations are filled in with appropriate citations and hyperlinks.

<img src="docs/screenshots/pages.png" alt="A rendered chronology page: each quotation is shaded, cited, and links to its source" width="640">

Quotations aren't limited to words. Where the text can't be trusted, as with a scanned delivery receipt whose OCR reads the signature line as "Consignee signature: : ae ai", a quotation can be a picture of the page. And a quotation from a spreadsheet can be a block of cells:

````markdown
::q{#signed as=image highlight=yes}

::q{#log}

```refs
{"id": "signed", "doc": "sha256:a9da…", "layer": "sha256:8ce1…", "select": {"char": [551, 657]}, "quote": {"exact": "‘Delivery date: 2/24/26 3 Time: 2:47 pm\nConsignee signature: : ae ai…", …}}
{"id": "log", "doc": "sha256:d90b…", "layer": "sha256:4ca4…", "select": {"cells": "B33:N33"}, "quote": {"exact": "2026-02-24\t14:52\t4\tTri-County Freight Lines\t…"}}
```
````

The picture is cropped from the page itself, with the quoted words highlighted, and the words behind it are still checked against the text layer. The cells' text is the reference's fingerprint, so a changed cell breaks the reference rather than silently changing the quotation.

<img src="https://ellbur.github.io/adhocdocs/page-image-cells.png" alt="A rendered page: a highlighted picture of the carrier's receipt showing the signature and the printed name TK, then a row of the dock receiving log as a table, each captioned with its source" width="640">

## Setup

Using [uv](https://docs.astral.sh/uv/):

```sh
uv run adhoc gui
```

## Design

[docs/DESIGN.md](docs/DESIGN.md)

For details see module docstrings and `--help`.
