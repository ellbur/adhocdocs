"""A table of elements: what supports each, what cuts against it, and a status worked out from both."""

from itertools import zip_longest


def status(x) -> str:
    if x.get("support"):
        return "Contested" if x.get("against") else "Supported"
    return "Only against" if x.get("against") else "**Gap**"


def build(g, plan):
    g.title(plan["title"], wide=True)
    g.text(plan.get("intro"))

    def cells(xs):
        return [(f"{x['why']}: " if x.get("why") else "") + g.quote(x["passage"]) for x in xs or []] or ["—"]

    rows = []
    for x in plan["elements"]:
        head = [f"**{x['element']}**", status(x) + (" " + g.checked(x["searched"]) if x.get("searched") else "")]
        # one document to a row, the element named on the first
        rows += [[*(head if i == 0 else ["", ""]), *row]
                 for i, row in enumerate(zip_longest(cells(x.get("support")), cells(x.get("against")), fillvalue=""))]
    count = [status(x) for x in plan["elements"]]
    g.text(" · ".join(f"{count.count(s)} {s.strip('*').lower()}" for s in dict.fromkeys(count)))
    g.table(["To show", "Status", "For", "Against"], rows)
    g.text("“Supported” means a document is cited for it and none against it, not that it is proved.")
