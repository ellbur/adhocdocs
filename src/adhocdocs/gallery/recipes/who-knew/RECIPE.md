---
title: Who knew what, when
blurb: "People across, facts down: the first document that shows each person knew."
order: 40
---

For notice, knowledge, "when did she find out?".

`analyze trace` follows a fact from document to document and says who got it
from whom. For each person and fact, cite the *earliest* document that shows
they knew: they wrote it, or it was sent to them. Being sent something isn't
reading it: say `"how": "was sent"`, not "knew".

```json
{"title": "Who knew the pallet was in quarantine?", "people": ["Tom Kettering", "Zoë Müller"],
 "facts": [
  {"fact": "The pallet was in the quarantine cage",
   "known": {"Tom Kettering": {"passage": {"in": "…", "from": "…"}, "how": "wrote it"}}}]}
```

A *passage* says where the words are, never what they are:
`{"in": "<doc>", "from": "<roughly its first words>"}`, with `"to"`, `"paras"` or
`"item"` for how far it goes, or `{"loc": "<a search hit's loc>"}`
(`page ref add --help`). One that isn't clear stops the build and lists the
candidates: add `"pick": N`, or a longer `"from"`.

Each cell's date is its document's own, read from the document. `"date"`
replaces it only when the passage gives another ("I told you on the 2nd").
People not in `known` are shown as nothing cited, which isn't that they
didn't know. The passages are quoted in full under the table.
