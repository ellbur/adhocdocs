---
title: Proof chart
blurb: "What has to be shown, what shows it, what cuts against it, and where the gaps are."
order: 30
---

For "can we prove it?", elements of a claim or defense, getting ready for a
motion or a deposition.

Get the elements from the user or the contract; say so if they are your own
understanding of the law, which a lawyer should check. For each, look for
what cuts against it as hard as for what supports it.

```json
{"title": "Goods delivered and accepted", "intro": "…",
 "elements": [
  {"element": "The goods arrived",
   "support": [{"passage": {"in": "…", "from": "…"}, "why": "the carrier's receipt"}],
   "against": [{"passage": {"in": "…", "from": "…"}, "why": "receiving has no record"}],
   "searched": "for an element with no support: the query that came up empty"}]}
```

A *passage* says where the words are, never what they are:
`{"in": "<doc>", "from": "<roughly its first words>"}`, with `"to"`, `"paras"` or
`"item"` for how far it goes, or `{"loc": "<a search hit's loc>"}`
(`page ref add --help`). One that isn't clear stops the build and lists the
candidates: add `"pick": N`, or a longer `"from"`.

The status of each element (supported, contested, only against, a gap) is
worked out from what is cited, not from the plan. It says what the documents
have, not who wins. A gap should have `searched`: read what the
query finds first, since the page says none of it is what was missing.
