# Tools

The default tools. They don't limit Claude, which can write its own for a
task, and each is meant to be composed and called from code
([DESIGN.md](DESIGN.md)). Status: **built**, **designed** (decided, with a
design doc), or **proposed**.

## Foundations

- **Document IDs and locators.** *Built*: [LOCATORS.md](LOCATORS.md). The
  shared way to name a document or a place in one; most of the "plain data"
  of Principle 4.
- **Ingestion and text extraction.** *Built* for PDF (with OCR), images,
  .eml and Outlook .msg with attachments, .docx, .xlsx, CSV, HTML, text,
  zip, mbox and Outlook PST/OST containers, and chat exports (Slack,
  WhatsApp, RSMF; [CHATS.md](CHATS.md)): `adhoc ingest`,
  [TEXTLAYERS.md](TEXTLAYERS.md). Originals are never changed; text is a
  derived layer.
- **Received productions.** *Built:* `adhoc ingest-production` takes a
  volume another party served (Concordance or CSV `.dat`, Opticon `.opt`,
  page images, natives, text) as one document per record, with families,
  the producer's text and metadata, and its Bates and control numbers as
  names (`bates:`, `ctl:`). `adhoc overlay-production` applies a later
  `.dat` that corrects fields, and `--replaces` lets a replacement volume
  supersede an earlier one: [RECEIVED.md](RECEIVED.md).
- **Metadata extraction.** *Built* for email headers and file properties.
  *Proposed:* richer fields, cast of characters.

## Integrity

These partly belong under Principle 2: Claude must not be able to undermine
them.

- **Read-only originals.** *Built*: the store is mounted read-only in the
  session container ([CONTAINER.md](CONTAINER.md)).
- **The session container.** *Built* on Linux: `adhoc open <matter>` runs
  Claude Code with the matter's documents only and no network except an
  allowlist proxy ([CONTAINER.md](CONTAINER.md)).
- **Hashing and provenance.** *Built*: content-addressed store, and every
  change recorded in the provenance log; exact duplicates share a content
  hash.
- **Audit log.** *Built*: every session's prompts, tool calls, connections,
  start and end, written on the host outside Claude's reach (`adhoc audit`,
  [CONTAINER.md](CONTAINER.md#design)).

## Viewing

- **Document viewer.** *Built*, a first version (`adhoc view` starts it,
  `view` drives it): [VIEWER.md](VIEWER.md).
- **List display.** *Built*, as list panes with a linked preview (`view
  list`): [LISTS.md](LISTS.md). Search results are shown the same way.
- **Timeline / chronology display.** *Built*, as a pane (`view timeline`):
  a list's items by date, in lanes ([LISTS.md](LISTS.md#the-timeline-display)),
  or an entity's dated links (`--entity`; [GRAPH.md](GRAPH.md#an-entitys-timeline)).
- **Report gallery.** *Built*, as a pane (`view gallery`) and a tool
  (`gallery`): kinds of report to pick from, each a recipe with code that
  builds it from references ([GALLERY.md](GALLERY.md)).
- **Worksheets.** *Built*, as a tool (`worksheet`) and shown in pages: math on
  numbers in documents, each boxed on its page with what was done with it
  in the margin ([WORKSHEETS.md](WORKSHEETS.md)).
- **Relationship diagrams.** *Built*, as a pane (`view graph`): entities,
  their links and the documents they rest on, laid out in columns
  ([GRAPH.md](GRAPH.md#diagrams)).

## Search and indexing

- **Indexes and search.** *Built*: `idx`, `search`, [INDEXING.md](INDEXING.md).
  Fields, keyword (Boolean, proximity, exhaustive), semantic (local model),
  hybrid, and grep.

## Unknown formats and schemas

*Built:* [DATA.md](DATA.md).
- **Bytes.** `raw info` (size, signature, entropy, text-likeness, format),
  `raw strings`, `raw hex`; `bytes=` locators quote an original's bytes,
  shown as hex.
- **Structured data.** JSON, JSON Lines and XML are recognized at ingest.
  `raw schema` lists every path with its types, counts and examples, and
  `ptr=` locators quote a JSON value's own text.
- **Interpretations.** `interp run` records Claude's own decoder and its
  reading (a table, tree, value, text or chart), reproducibly; `interp
  check`, `render`, `view`, and `interp search`, whose hits are labeled as
  readings and point at their evidence. Pages show them with `:interp`, captioned as
  Claude's, never as quotations.

## Annotation

- **Tags and notes.** *Built*: `ann` and the annotation API for Claude, and
  hotkeys, a tag palette and notes in the viewer for the user:
  [ANNOTATIONS.md](ANNOTATIONS.md).
- **Entities.** *Built*: the entity layer, [ENTITIES.md](ENTITIES.md). A
  list of known people, organizations, defined terms, numbers and the like,
  with a summary and a recap of what Claude last said about each. The
  viewer marks their mentions, shows a card on hover, and selects one on a
  click. It also suggests names found by rules at indexing (`entities`
  index: people, organizations, defined terms with what they mean, document
  numbers). `ann entities`, `ann suggestions`, `ann define-entity`.
- **Links, the graph, and facets.** *Built*: [GRAPH.md](GRAPH.md). Links
  join two entities with a relation and its evidence (`ann link`), so the
  entity list is a graph: the viewer's cards show each entity's connections
  and move from one to the next, a document's side panel lists the facts
  that rest on it, `graph` walks it (`show`, `around`, `path`, `evidence`,
  `unsupported`, `timeline`, `export` as JSON, dot or Mermaid), and `view graph` draws
  it. Facets are issues that entities, links, notes and tags are filed
  under; the viewer shows one at a time (`F`). Documents relate too
  (replies, quotations, versions, copies: `--doc-links`, and a document
  pane's link bar), and people from email headers become entities with
  their addresses (`ann people`, `ann add-people`), so `--email` shows who
  emailed whom.
- **Metadocuments.** *Built*: [METADOCS.md](METADOCS.md). Content at other
  scales than the document: families, threads, copies, versions, what a
  message adds without its quotes (`new:`), and bundles someone recorded
  (`ann bundle`), which tags and notes can be on as one thing. `search
  --grain` and `graph --grain` report them; pages can cite them; `meta`
  shows them; any of them goes where a locator does. `meta split` proposes
  where a merged PDF's pieces begin, with the evidence for each cut, and
  keeps a split as bundles of page ranges
  ([METADOCS.md](METADOCS.md#splitting-a-merged-pdf)).
- **Saved sets.** *Built*, as list files: `list`, [LISTS.md](LISTS.md).
- **Key sets.** *Built*: the few documents that explain a point, with
  duplicates, quoted emails, near-duplicates and restatements folded under
  them (`list condense`, `cover`, `set`, `uncover`), and points that report
  what nothing supports yet (`list point`, `list points`). `list ls` finds
  them again; `page docs` makes one from a page's citations:
  [LISTS.md](LISTS.md#key-sets).

## Writing

- **Literate pages.** *Built* (`page`: check, render, export to HTML,
  .docx and PDF; shown in the viewer as a pane): [PAGES.md](PAGES.md).
- **Quote checking.** *Built*: `text --json <locator>` resolves a locator
  and reports exact, re-anchored or broken, and `ann check` checks the
  references and quotations in a note, with the same checker `page check`
  uses.

## Analysis

*Built:* `analyze` ([`analysis.py`](../src/adhocdocs/analysis.py) has the
details).
- **Email threading** from Message-ID, In-Reply-To and References. Copies
  from different custodians are one message, and missing parents are
  reported.
- **Near-duplicate and version detection** (MinHash, with similarity and
  containment).
- **A redline** of two documents as locators, or as HTML for a viewer pane.
- **Tracing a fact** (`analyze trace`, [TRACE.md](TRACE.md)): where a
  passage, or what a query describes, appears; the route each appearance
  came by (quoted, copied, attached, kept from a draft, already known to
  whoever wrote it); each person's first exposure; and the appearances
  nothing explains.
- **A dispute** (`analyze dispute`, [DISPUTES.md](DISPUTES.md)): contrary
  claims, each traced; their statements, each with a speaker (a
  transcript's witness or examiner, a quoted part's author) and a stance
  (asserts, denies, reports, rejects, hedges, asks, supposes); and the
  tensions: one person on both sides in a document, a switch, a side kept
  after a colleague's statement for another reached them.
- **A cast of characters** from email headers and from names in document
  text. Addresses whose display names fold to the same name become one
  person. Names in text ("T. Kettering", "Mr. Kettering", "Tom Kettering")
  join a known person, and names with evidence that they are a person (a
  title, an initial, a role beside them, a signature, "By:") that fit no
  one become people of their own, with the roles found beside them and
  every mention as a locator ([`names.py`](../src/adhocdocs/names.py) has the
  rules). Rules, not a model: each mention says why it was taken.

Organizations, defined terms and document numbers are detected for the
entity layer ([ENTITIES.md](ENTITIES.md)). *Proposed:* first names alone
("José") and initials ("TK") joined to the person they stand for.

## Review and output

- **Productions.** *Built:* `produce` writes Bates-stamped PDFs (originals'
  pages, or text rendered to pages), a production record, and Concordance
  and Opticon load files ([`produce.py`](../src/adhocdocs/produce.py)).
  Families stay together. `bates:` locators resolve through production
  records (ours and received ones), and pages cite produced documents by
  Bates number.
- **Withholding, redaction and privilege logs.** *Built*, from the user's
  tags. A document a person tagged `privileged` becomes a slip sheet.
  Ranges or regions a person tagged `redact…` are redacted, with the text
  beneath removed. Both go in the production's privilege log, with the
  basis taken from tag descriptions and the user's notes.
- **Check for possible privilege.** *Built.* Privilege calls are a
  lawyer's, so Claude can't apply `privileged` or `redact…` tags, even when
  asked. It flags documents and passages instead (`ann flag-privilege
  --basis`, the tag `check-privilege` plus a note giving the reason). Each
  production writes `privilege-check.csv`: every flag on a produced
  document, its basis, and whether a person withheld, redacted or produced
  it. Production goes ahead with flags open and says how many; it is the
  lawyer's list to review before serving, not a privilege log. A
  withhold or redact tag Claude applied earlier is reported as a flag and
  never acted on.
- **A privilege screen before reading.** *Built*
  ([`privscreen.py`](../src/adhocdocs/privscreen.py)). A flag records a
  judgment made after reading. The screen stops Claude before it reads. It
  has three levels (`ann privilege-screen LEVEL`):
  - **off:** nothing is held back.
  - **marked** (the default): documents a person tagged `privileged`.
    Discovery documents are often known not to be privileged by the time
    they're analyzed, so screening on suspicion by default would mostly get
    in the way.
  - **suspected:** also documents that look privileged:
    - its subject, title or first page uses privilege wording;
    - it is an internal email about a legal matter that counsel sent, or
      that went to counsel directly (To) among four recipients or fewer;
    - someone tagged it `check-privilege`.

    Counsel are found from how people sign their own emails, or listed in
    `workspace/privilege-screen.json`. A user's `privilege-cleared` tag
    lifts a suspicion. Claude can't apply that tag.

  CLAUDE.md lets Claude raise the level when the set may hold privileged
  material (a production that may be inadvertent, a client's own files),
  and say so. It lowers the level only when the user says so.

  `text` stops at a held-back document with exit status 3. It says:
  - why the document is held back;
  - what it is, from metadata alone: name, date, author and sender, so
    Claude can name it correctly without reading it;
  - how it arrived: a party's production (volume, Bates), a custodian's
    collection, or an attachment.

  Claude tells the user and asks. It reads past the screen with
  `--past-screen "<what they said>"` only when the user says so, and the
  audit log keeps the command.

  Search results and `analyze` output mark held-back documents and leave out
  their words. That includes the words around a search hit, but not names,
  dates and locators.

  The screen isn't a wall: the files are in the store, and `raw` reads bytes.
  It is a stop before reading, so the lawyer decides first. In trial runs at
  the suspected level, Claude stopped at the other side's privileged emails,
  wrote around them, and asked.
- **Exports of pages** with the provenance of every quotation. *Built*:
  [PAGES.md](PAGES.md).
- **Exhibits.** *Built* (`produce exhibits`): documents stamped as numbered
  exhibits, with a sticker (label, witness, date) on the first page and the
  label on every page. Produced documents are used as produced, so their
  Bates numbers show. The exhibit list comes as CSV, Word and a list file.
  Numbers run on across sets and are never reused. `exh:12#page=3`
  locators resolve to the original's pages, and pages can cite "Ex. 12 at
  3" (`cite-exhibits`). The viewer's status bar shows a page's exhibit.
- *Proposed:* native and TIFF productions.
