"""A table of people for each side: role, why they matter, and the words that show it."""


def build(g, plan):
    g.title(plan["title"], wide=True)
    g.text(plan.get("intro"))
    for x in plan["groups"]:
        g.heading(x["group"])
        g.table(["Who", "Role", "Why they matter", "In the documents"],
                [[f"**{p['name']}**", p.get("role"), p.get("matters"),
                  g.quote(p["passage"]) if p.get("passage") else "*not cited*"] for p in x["people"]])
