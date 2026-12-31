---
title: Two sides
blurb: "Each issue in a row, each side’s own words next to the other’s."
order: 20
---

For "what do they each say?", contradictions, a mediation statement's table.

`analyze dispute` finds who takes which side of a claim. Take the clearest
statement of each side on each issue, by someone who speaks for it. Quote
enough that it isn't out of context.

```json
{"title": "Was the pallet delivered?", "sides": ["Harrowgate", "Bellwether"],
 "issues": [
  {"issue": "Did it reach Dock 4?",
   "says": [[{"in": "…", "from": "…"}], [{"in": "…", "from": "…"}]],
   "note": "What the difference turns on (optional).",
   "searched": "a query that would have found the missing side's answer (optional)"}]}
```

A *passage* says where the words are, never what they are:
`{"in": "<doc>", "from": "<roughly its first words>"}`, with `"to"`, `"paras"` or
`"item"` for how far it goes, or `{"loc": "<a search hit's loc>"}`
(`page ref add --help`). One that isn't clear stops the build and lists the
candidates: add `"pick": N`, or a longer `"from"`.

`says` has a list of passages for each side, in the order of `sides`. An empty
one is shown as no statement cited. Give `searched` then, so the reader sees
what was looked for; read what it finds first, since the page says none of it
is the missing statement. More than two sides work, up to about four.
