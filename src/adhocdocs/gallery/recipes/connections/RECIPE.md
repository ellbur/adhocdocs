---
title: Connections
blurb: "People, companies and contracts as a diagram, with the documents behind each line."
order: 90
---

For "how are these people connected?".

The diagram draws the entity list's links, so record them first, each with
its evidence:

    ann link "Tom Kettering" "works for" "Bellwether Marine" --see <locator>
    view graph "Tom Kettering" --depth 2        around someone
    view graph --facet delivery                 one issue's

A click on a line opens its evidence. `graph unsupported` lists links with
none: find it, or tell the user which are inference. `ann --help` and
`graph --help` have the rest. For a written version of one person's
connections, `graph page`.
