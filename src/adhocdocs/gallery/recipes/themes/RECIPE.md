---
title: Themes
blurb: "An overview at a glance: a few cards, each opening to its documents."
order: 60
---

For "what is all this about?", a first look at a production.

Sample widely, then name three to eight themes a reader would care about.
Each has a search that gathers its documents (or a list file you made), so
the count on its card is the search's, not yours.

```json
{"title": "What these documents are about", "intro": "…",
 "themes": [
  {"title": "The pallet that never arrived", "about": "Three weeks of emails over whether Dock 4 received it.",
   "query": "pallet AND (received OR delivery)", "where": "kind:email"}]}
```

`query` is a keyword query (`search --help`) and `where` its filter; or give
`docs`, a list of document locators you picked. Look at what each search
finds before building: a theme with half the matter in it says nothing. The
page says how many documents are in no theme.
