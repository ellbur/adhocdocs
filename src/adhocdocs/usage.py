"""What this matter has used of the Anthropic API, from its audit log: the
☰ menu's Usage pane in the viewer (and ``adhoc usage``).

The API key on this computer pays for two things, each request of which is a
``model-request`` line in the matter's audit log:

- **agents started in the viewer** (worker.py, docread.py), with each request's tokens, so
  they are counted and priced;
- **OpenCode sessions** (llm_gateway.py), which record each request but not
  yet its tokens, so they are only counted.

Claude Code sessions aren't here: they use Claude Code's own sign-in, not
the key, and the matter only sees their traffic as a tunnel.
"""

import html

from .audit import AuditLog, audit_dir
from .matter import Matter

# $ per million tokens, for the models a request is priced for; others are counted, not priced
PRICES = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
}
# a prompt longer than this many tokens is priced at the second card (Haiku 5.5: 5x)
LONG = {"claude-haiku-5-5": (100_000, {"input": 0.50, "output": 2.50, "cache_read": 0.05, "cache_write": 0.625})}
SOURCES = {"worker": "Agents started in the viewer", "gateway": "OpenCode sessions"}
KINDS = ("input", "output", "cache_read", "cache_write")


def cost(model: str, tokens: dict) -> float | None:
    """What one request cost, from its tokens. (Summed over several requests, a long one's tokens
    count at the first card unless the total is long too: price each request.)"""
    p = PRICES.get(model)
    if p is None:
        return None
    if model in LONG and sum(tokens.get(k) or 0 for k in ("input", "cache_read", "cache_write")) > LONG[model][0]:
        p = LONG[model][1]
    return sum((tokens.get(k) or 0) * p[k] for k in KINDS) / 1e6


def summary(m: Matter) -> dict:
    """{"rows": [{source, label, model, requests, tokens, cost_usd, first, last}], "cost_usd", "unpriced"}:
    one row per source and model, the most used first."""
    rows = {}
    for e in AuditLog(audit_dir(m)).read() or ():
        if e.get("kind") != "model-request":
            continue
        src = e.get("source") or "?"
        model = e.get("model") or ""
        r = rows.setdefault((src, model), {"source": src, "label": SOURCES.get(src, src), "model": model or None,
                                           "requests": 0, "tokens": None, "cost_usd": None,
                                           "first": e.get("at"), "last": e.get("at")})
        r["requests"] += 1
        r["last"] = e.get("at") or r["last"]
        t = e.get("tokens")
        if isinstance(t, dict):
            r["tokens"] = {k: (r["tokens"] or {}).get(k, 0) + (t.get(k) or 0) for k in KINDS}
            c = cost(model, t)
            if c is not None:
                r["cost_usd"] = (r["cost_usd"] or 0) + c
    out = sorted(rows.values(), key=lambda r: -r["requests"])
    for r in out:
        if r["cost_usd"] is not None:
            r["cost_usd"] = round(r["cost_usd"], 5)
    priced = [r["cost_usd"] for r in out if r["cost_usd"] is not None]
    return {"rows": out, "cost_usd": round(sum(priced), 5) if priced else None,
            "unpriced": sum(r["requests"] for r in out if r["cost_usd"] is None)}


def _n(x) -> str:
    return f"{x:,}"


def _usd(x) -> str:
    return "—" if x is None else f"${x:,.2f}" if x >= 1 else f"${x:,.4f}" if x else "$0"


def pane_html(m: Matter) -> str:
    s = summary(m)
    e = html.escape
    out = ["<h2>Usage of the Anthropic API</h2>",
           f"<p class=\"adhoc-query\">In {e(m.root.name)}, paid for with the API key on this computer.</p>"]
    if not s["rows"]:
        out.append("<p>Nothing yet: no agent on an explore map has run, and no OpenCode session has asked "
                   "the model anything.</p>")
    else:
        out.append('<table class="adhoc-list"><thead><tr><th>What</th><th>Model</th><th>Requests</th>'
                   "<th>Tokens in</th><th>Tokens out</th><th>Cost (estimated)</th><th>Last (UTC)</th></tr></thead><tbody>")
        for r in s["rows"]:
            t = r["tokens"]
            tin = _n(t["input"] + t["cache_read"] + t["cache_write"]) if t else "not recorded"
            tout = _n(t["output"]) if t else "not recorded"
            out.append(f"<tr><td>{e(r['label'])}</td><td>{e(r['model'] or '—')}</td><td>{_n(r['requests'])}</td>"
                       f"<td>{tin}</td><td>{tout}</td><td>{_usd(r['cost_usd'])}</td>"
                       f"<td>{e(str(r['last'] or '')[:16].replace('T', ' '))}</td></tr>")
        out.append("</tbody></table>")
        if s["cost_usd"] is not None:
            out.append(f"<p><b>{_usd(s['cost_usd'])}</b> in all, estimated from the tokens each request used"
                       + (f"; {_n(s['unpriced'])} more requests aren't priced (their tokens aren't recorded)."
                          if s["unpriced"] else ".") + "</p>")
    out.append("<p class=\"adhoc-query\">Claude Code sessions aren't counted here: they use Claude Code's own "
               "sign-in, not this key. Its <code>/usage</code> command shows what they've used.</p>")
    return "\n".join(out)
