"""A search's emails as a list, for a timeline with a lane for each sender."""


def build(g, plan):
    where = plan.get("where") or "kind:email"
    items = g.search(plan.get("query"), where)
    if not items:
        raise ValueError("the search finds no emails")
    g.list("", plan["title"], items, query=" ".join(filter(None, [plan.get("query"), where])))
    g.show.append(f"view timeline {g.list_path()} --lanes from")
