---
title: Key documents
blurb: "The few that matter most, each pictured with the words that make it matter."
order: 70
---

For "show me the hot documents", exhibits to talk through, a meeting.

Five to ten, in the order you would show them. `why` says what the document
does for the case, in a line. Good for things to *look at*: a signed
receipt, a handwritten note, a page of a contract.

```json
{"title": "The documents that matter",
 "documents": [{"title": "The delivery receipt", "why": "Signed “TK”, no exceptions noted.", "passage": {"in": "…", "from": "…"}}]}
```

A *passage* says where the words are, never what they are:
`{"in": "<doc>", "from": "<roughly its first words>"}`, with `"to"`, `"paras"` or
`"item"` for how far it goes, or `{"loc": "<a search hit's loc>"}`
(`page ref add --help`). One that isn't clear stops the build and lists the
candidates: add `"pick": N`, or a longer `"from"`.

Each is a picture of the lines the passage is on, highlighted. `"as": "text"`
shows the words instead, and is better for a long email. It also makes a list
of the documents, to step through (`view list`).
