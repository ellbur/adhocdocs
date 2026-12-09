"""What to file under an issue: an agent's suggestions, for the user to take or leave (#135).

Issues (facets, docs/GRAPH.md) are filed by hand or by Claude in the
chat. This is the viewer's way to ask without the chat: pick an issue, and
Claude Sonnet reads the matter's entity list, links, notes, tags and
bundles, and suggests the ones that bear on it, each with why. Nothing is
filed until the user takes a suggestion (the viewer files it as theirs).

One request, not a search loop: what can be filed is already short text
(a name and its summary, a link's sentence, a note), so the agent reads it
all at once. What it suggested is kept (``workspace/suggestions/KEY.json``,
KEY from the issue's name) for the viewer's Suggestions pane; what the user
already filed, and what they turned down (``--skip``), isn't suggested again.

    adhoc worker suggest --facet NAME [--skip ITEM,ITEM…]
"""

import hashlib
import json
import signal
import time

from . import annotations, keys
from .matter import Matter
from .usage import cost as price
from .worker import Stopped, emit

MODEL = "claude-sonnet-5-5"
MOST = 40                         # suggestions at most
DIR = "suggestions"
TIERS = ["central", "related"]    # what the issue turns on; what bears on it (shown folded)

SYSTEM = """\
You help a lawyer organize a legal matter by issue. An issue is a line of \
the case ("delivery", "notice", "damages"); the lawyer files the matter's \
entities, links between them, notes and tags under the issues they bear on, \
so that picking an issue shows what matters to it and dims the rest. You \
suggest what to file under one issue; the lawyer takes or leaves each \
suggestion. Work only from what is listed, and answer by calling `suggest`."""

ASK = """\
The issue: {facet}{description}

Already filed under it:
{filed}

Not filed under it (each with its id):
{items}

Suggest the items above, not filed yet, that bear on this issue, \
whichever way they cut, and sort each into one of two tiers:
- `central`: the issue turns on it. A lawyer working the issue needs it in \
front of them: the clause that governs it, the record that proves or \
disproves it, the person whose act or knowledge is in question.
- `related`: it bears on the issue, but the issue doesn't turn on it: \
background, context, what leads to or follows from it, or what matters more \
to another issue.
Be strict about `central`: when in doubt, `related`. Leave out what only \
shares a word with the issue, and the parties or things that run through \
every issue unless this one turns on them in particular. Central ones first, \
the best first within each tier; at most {most} in all. For each: `item`, \
its id exactly as listed; `tier`; and `why`, in your own words, at most \
about 15. If none bear on it, suggest none and say so in `note`; otherwise \
`note` is ""."""

TOOL = {"name": "suggest", "description": "The items to suggest filing under the issue.", "strict": True,
        "input_schema": {"type": "object", "additionalProperties": False, "required": ["suggestions", "note"],
                         "properties": {"note": {"type": "string"}, "suggestions": {"type": "array", "items": {
                             "type": "object", "additionalProperties": False, "required": ["item", "tier", "why"],
                             "properties": {"item": {"type": "string"}, "tier": {"type": "string", "enum": TIERS},
                                            "why": {"type": "string"}}}}}}}


def key(facet: str) -> str:
    """Where an issue's suggestions are kept: from its name (any characters), the same in the viewer."""
    return hashlib.sha256(facet.encode("utf-8")).hexdigest()[:16]


def path(m: Matter, facet: str):
    return m.workspace / DIR / f"{key(facet)}.json"


def clip(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def candidates(ann: annotations.Annotations, m: Matter) -> dict[str, dict]:
    """Everything that can be filed: item key ("entity:e_1") -> {item, kind, label, detail}."""
    out = {}
    names = {e["entity"]: e["name"] for e in ann.entities.values()}
    for e in ann.entities.values():
        out[f"entity:{e['entity']}"] = {"item": {"entity": e["entity"]}, "kind": "entity",
                                        "label": f"{e['name']} ({e.get('kind') or 'other'})",
                                        "detail": clip(e.get("summary") or e.get("recap") or "", 300)}
    for ln in ann.links.values():
        out[f"link:{ln['link']}"] = {"item": {"link": ln["link"]}, "kind": "link",
                                     "label": f"{names.get(ln['from'], '?')} {ln['rel']} {names.get(ln['to'], '?')}",
                                     "detail": clip(ln.get("summary") or "", 200)}
    rows = _rows(m)
    for n in ann.notes.values():
        if n.get("parent"):
            continue                    # a reply goes where its thread is
        d = str((n.get("target") or {}).get("doc") or "").removeprefix("doc:")
        r = rows.get(d) or {}
        name = r.get("subject") or r.get("name") or ""
        out[f"note:{n['note']}"] = {"item": {"note": n["note"]}, "kind": "note", "label": clip(n.get("body"), 300),
                                    "detail": f"on {clip(name, 120)}" if name else ""}
    for t in ann.definitions.values():
        out[f"tag:{t['tag']}"] = {"item": {"tag": t["tag"]}, "kind": "tag", "label": t["tag"],
                                  "detail": clip(t.get("description") or "", 200)}
    for b in ann.bundles.values():
        out[f"bundle:{b['bundle']}"] = {"item": {"bundle": b["bundle"]}, "kind": "bundle", "label": b["name"],
                                        "detail": clip(b.get("summary") or "", 200)}
    return out


def _rows(m: Matter) -> dict:
    """The documents' fields (title, sender, date), for naming what a note is on."""
    from .index import open_index
    try:
        return open_index(m, "fields").rows()
    except Exception:
        return {}


def run(m: Matter, facet: str, skip=()) -> dict:
    """The viewer's job: progress and the suggestions as JSON lines on stdout (worker.emit)."""
    def stop(*_):
        raise Stopped
    before = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        ann = annotations.Annotations.load(m)
        f = ann.facets.get(facet)
        if f is None:
            raise ValueError(f"no issue {facet!r}")
        emit(type="start", facet=facet, model=MODEL)
        every = candidates(ann, m)
        filed = set(ann.filed.get(facet, {}))
        skip = set(skip)
        # ids the model sees: short, and only these can be suggested
        ids, lines = {}, []
        for k, c in every.items():
            if k in filed or k in skip:
                continue
            i = f"i{len(ids) + 1}"
            ids[i] = k
            lines.append(f"{i} [{c['kind']}] {c['label']}" + (f" — {c['detail']}" if c["detail"] else ""))
        if not ids:
            out = {"facet": facet, "suggestions": [], "note": "Everything is filed under it already, or was turned down."}
            emit(type="done", state="done", **out)
            return out
        shown_filed = [f"[{every[k]['kind']}] {every[k]['label']}" for k in filed if k in every][:60]
        prompt = ASK.format(facet=facet, description=f" ({f['description']})" if f.get("description") else "",
                            filed="\n".join(shown_filed) or "(nothing yet)", items="\n".join(lines), most=MOST)
        emit(type="progress", step="reading", items=len(ids))
        got, usage = ask(m, facet, prompt)
        sugg, seen = [], set()
        for s in got.get("suggestions") or []:
            k = ids.get(str(s.get("item", "")).strip())
            if not k or k in seen:
                continue
            seen.add(k)
            c = every[k]
            tier = s.get("tier") if s.get("tier") in TIERS else "related"
            sugg.append({"key": k, "item": c["item"], "kind": c["kind"], "label": c["label"], "detail": c["detail"],
                         "tier": tier, "why": clip(s.get("why"), 200)})
            if len(sugg) >= MOST:
                break
        sugg.sort(key=lambda x: TIERS.index(x["tier"]))      # stable: the agent's order within a tier
        out = {"facet": facet, "suggestions": sugg, "note": clip(got.get("note"), 300), "model": MODEL,
               "looked_at": len(ids), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "cost_usd": round(price(MODEL, usage) or 0.0, 5)}
        p = path(m, facet)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
        emit(type="done", state="done", **out)
        return out
    except Stopped:
        emit(type="done", state="stopped")
        return {"state": "stopped"}
    except Exception as e:
        emit(type="error", error=str(e))
        raise
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)


def ask(m: Matter, facet: str, prompt: str) -> tuple[dict, dict]:
    import anthropic
    k = keys.get("anthropic")
    if not k:
        raise RuntimeError("no Anthropic API key: add one in the launcher (or set ANTHROPIC_API_KEY)")
    client = anthropic.Anthropic(api_key=k, max_retries=2, timeout=300)
    t0 = time.monotonic()
    resp = client.beta.messages.create(model=MODEL, max_tokens=16000, system=SYSTEM, tools=[TOOL],
                                       output_config={"effort": "medium"},
                                       messages=[{"role": "user", "content": prompt + "\n\nAnswer by calling `suggest`."}],
                                       betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    u = resp.usage
    n = {"input": u.input_tokens or 0, "output": u.output_tokens or 0,
         "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
         "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
    try:
        from .audit import AuditLog, audit_dir
        AuditLog(audit_dir(m)).append(source="worker", kind="model-request", model=MODEL, task="suggest", facet=facet,
                                      tokens=n, stop=resp.stop_reason, ms=int((time.monotonic() - t0) * 1000),
                                      request_id=getattr(resp, "_request_id", None))
    except OSError:
        pass
    if resp.stop_reason == "refusal":
        raise RuntimeError("the model declined")
    use = next((b for b in resp.content if b.type == "tool_use" and b.name == "suggest"), None)
    if use is None:
        raise RuntimeError("the agent didn't answer")
    return dict(use.input), n
