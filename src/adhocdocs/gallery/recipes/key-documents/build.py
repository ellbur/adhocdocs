"""Each document pictured at the lines that matter, with why; and the same documents as a list to step through."""


def build(g, plan):
    g.title(plan["title"])
    g.text(plan.get("intro"))
    items = []
    for i, x in enumerate(plan["documents"], 1):
        g.heading(f"{i}. {x['title']}")
        g.text(x["why"])
        g.block(x["passage"], **({"as_": "image", "highlight": "yes"} if x.get("as", "image") == "image" else {}))
        items.append({"loc": g.loc(x["passage"]), "fields": {"event": x["title"], "why": x["why"]}})
    g.list("", plan["title"], items, columns=["event", "why", "date", "name", "tags"])
    g.show.append(f"view list {g.list_path()}")
