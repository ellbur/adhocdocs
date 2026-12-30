"""A page of dated entries, each with its quotation, and the same entries as a list for `view timeline`."""

MONTHS = "January February March April May June July August September October November December".split()


def spoken(day: str) -> str:
    y, *rest = day.split("-")
    if not rest:
        return y
    return f"{MONTHS[int(rest[0]) - 1]} {int(rest[1])}, {y}" if len(rest) > 1 else f"{MONTHS[int(rest[0]) - 1]} {y}"


def build(g, plan):
    g.title(plan["title"])
    g.text(plan.get("intro"))
    entries = [{**e, "date": e.get("date") or g.day(e["passage"]) or ""} for e in plan["entries"]]
    items = []
    for e in sorted(entries, key=lambda e: e["date"]):
        g.text(f"**{spoken(e['date']) if e['date'] else 'Undated'}.** {e['what']}")
        g.block(e["passage"], **({"as_": e["as"]} if e.get("as") else {}))
        items.append({"loc": g.loc(e["passage"]), **({"group": e["group"]} if e.get("group") else {}),
                      "fields": {"event": e["what"], **({"date": e["date"]} if e["date"] else {"undated": True})}})
    g.list("", plan["title"], items, columns=["date", "event", "name", "tags"])
    g.show.append(f"view timeline {g.list_path()}")
