---
title: Chronology
blurb: "What happened, in order. Each entry rests on a quotation, and the same entries open as a timeline."
order: 10
---

For "what happened?", "walk me through it", a statement of facts.

Search widely first (`search`, `analyze dates`), read what you find, and pick
the events that matter: 8 to 20 is a report, 60 is a log. Give what
*happened*, not that an email was sent, unless the sending matters. Where
accounts of a date differ, make an entry of each.

```json
{"title": "The Q-3 pallet, day by day",
 "intro": "A sentence or two: the answer first.",
 "entries": [
  {"date": "2026-02-24", "what": "The carrier records a delivery at Dock 4.", "group": "Delivery", "passage": {"in": "…", "from": "…"}}]}
```

A *passage* says where the words are, never what they are:
`{"in": "<doc>", "from": "<roughly its first words>"}`, with `"to"`, `"paras"` or
`"item"` for how far it goes, or `{"loc": "<a search hit's loc>"}`
(`page ref add --help`). One that isn't clear stops the build and lists the
candidates: add `"pick": N`, or a longer `"from"`.

`date` is when it happened (`YYYY-MM-DD`, `YYYY-MM` or `YYYY`), which may not be
the document's date: leave it out only when it is. `group` is the entry's lane
on the timeline (optional: who acted, or the issue). `as` is `image` for a
picture of the page (a signature, a stamp).

It makes the page and `lists/<page>.list.jsonl`; show both, `view timeline`
beside `page view`.
