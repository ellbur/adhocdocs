"""Cards side by side, each with the documents its search finds (or the ones picked) folded behind their count."""

from adhocdocs import locators


def build(g, plan):
    g.title(plan["title"], wide=True)
    g.text(plan.get("intro"))
    placed = set()
    doc = lambda it: g.m.state.follow(locators.parse(it["loc"], g.m.objects)["doc"])
    for i, x in enumerate(plan["themes"], 1):
        if x.get("docs"):
            items = [{"loc": loc} for loc in map(g.loc, x["docs"]) if loc]
        elif x.get("query") or x.get("where"):
            items = g.search(x.get("query"), x.get("where"))
        else:
            raise ValueError(f"theme {x['title']!r} needs a query, a where or docs")
        placed |= {doc(it) for it in items}
        g.list(str(i), x["title"], items, **({"query": x["query"]} if x.get("query") else {}))
        g.cluster(x["title"], x["about"], str(i))
    left = set(g.m.state.live_documents()) - placed
    g.text(f"{len(left):,} of the matter’s {len(g.m.state.live_documents()):,} documents are in none of these.")
