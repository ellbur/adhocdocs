"""A matrix, people by facts: each cell a date that opens the document, all quoted in full below."""


def build(g, plan):
    g.title(plan["title"], wide=True)
    g.text(plan.get("intro"))
    people, rows, quotes = plan["people"], [], []
    for f in plan["facts"]:
        extra = set(f["known"]) - set(people)
        if extra:
            raise ValueError(f"{', '.join(sorted(extra))}: in `known` but not in `people`")
        row, found = [f"**{f['fact']}**"], []
        for p in people:
            k = f["known"].get(p)
            if not k:
                row.append("—")
                continue
            day = k.get("date") or g.day(k["passage"]) or "undated"
            row.append(f"[{day}](ref:{g.ref(k['passage'])})" + (f" {k['how']}" if k.get("how") else ""))
            found.append((day, p, k))
        rows.append(row)
        quotes.append((f["fact"], sorted(found, key=lambda x: x[0])))
    g.table(["", *people], rows)
    g.text("A dash means no document is cited, not that they didn’t know.")
    for fact, found in quotes:
        g.heading(fact)
        for day, p, k in found:
            g.text(f"**{p}**, {day}" + (f", {k['how']}" if k.get("how") else "") + ":")
            g.block(k["passage"])
