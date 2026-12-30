---
title: Cast of characters
blurb: "Who everyone is: their role, and a line from the documents that shows it."
order: 50
---

For someone new to the matter, or witness and custodian lists.

Start from `analyze people` and `ann entities`. Give the people who matter,
the most central first, grouped by the side they are on. Cite where a
document shows the role (a signature block, an introduction). Record them as
entities too, if they aren't (`ann --help`), so hovering their names works.

```json
{"title": "Who's who", "groups": [
  {"group": "Bellwether Marine", "people": [
   {"name": "Zoë Müller", "role": "Purchasing", "matters": "Disputes the invoice.", "passage": {"in": "…", "from": "…"}}]}]}
```

A *passage* says where the words are, never what they are:
`{"in": "<doc>", "from": "<roughly its first words>"}`, with `"to"`, `"paras"` or
`"item"` for how far it goes, or `{"loc": "<a search hit's loc>"}`
(`page ref add --help`). One that isn't clear stops the build and lists the
candidates: add `"pick": N`, or a longer `"from"`.

With no passage, the role is shown as not cited.
