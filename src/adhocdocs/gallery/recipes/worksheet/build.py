"""A worksheet, and the documents' own pages with the math in their margins."""


def build(g, plan):
    sheet = {k: v for k, v in plan.items() if k != "intro"}
    g.title(plan["title"], wide=True)
    g.text(plan.get("intro"))
    w = g.worksheet(sheet)
    g.parts.append(f"::worksheet{{#{w}}}")
    g.heading("On the documents")
    g.parts.append(f"::worksheet{{#{w} as=pages}}")
