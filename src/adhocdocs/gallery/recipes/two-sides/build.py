"""A table: an issue in each row, a side in each column, their words in the cells."""

from itertools import zip_longest


def build(g, plan):
    g.title(plan["title"], wide=True)
    g.text(plan.get("intro"))
    sides, rows = plan["sides"], []
    for x in plan["issues"]:
        if len(x["says"]) != len(sides):
            raise ValueError(f"issue {x['issue']!r}: `says` needs a list of passages for each of the {len(sides)} sides")
        missing = "*No statement cited.*" + (" " + g.checked(x["searched"]) if x.get("searched") else "")
        cells = [[g.quote(p) for p in ps] or [missing] for ps in x["says"]]
        issue = f"**{x['issue']}**" + (f" {x['note']}" if x.get("note") else "")
        # one statement to a row, the issue named on the first
        rows += [[issue if i == 0 else "", *row] for i, row in enumerate(zip_longest(*cells, fillvalue=""))]
    g.table(["Issue", *sides], rows)
    g.text("The words in each column are quoted from the documents; the issues are your agent’s.")
