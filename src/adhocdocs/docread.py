"""An agent that reads one document for the lawyer reading it (#135): its
outline, to jump to its parts, and a search in plain English.

Started from a document pane in the viewer, on the host, like the map's
workers (worker.py, docs/WORKERS.md), but not a search loop: one request,
the document's whole text and the task, and a JSON answer. Both tasks
send the document as the same prefix, cached, so asking again within a few
minutes (another question, or the outline after a question) reads it from
the cache at a tenth of the price.

- **The document, in blocks.** Its text is cut into numbered blocks of a
  few lines (at blank lines and page breaks, else at about 500
  characters), each marked ``⟨N⟩``, with ``<page N>`` where a page starts.
  The model names a block and the first words of what it points at,
  exactly as written; the code finds those words in the block (and the
  next few), so a heading or a passage is placed to the character. Words
  it can't find fall back to the block. The model's words are never shown
  as the document's: an outline entry is its own label unless it is a
  heading found in the text, and a find says *why* in its own words.
- **The outline** is kept (``workspace/outlines/<text>.json``, keyed by the
  text, so copies share it), and the viewer shows it when the document is
  opened again. A finder's answers aren't kept.
- **Privilege:** a document the privilege screen holds back is never sent.
- **Record:** each request is a ``model-request`` in the audit log.

    adhoc worker outline --doc D [--layer L] [--again]
    adhoc worker find --doc D [--layer L] --query "..."
"""

import json
import re
import signal
import time
from dataclasses import dataclass, field

from . import keys, privscreen
from .matter import Matter
from .usage import cost as price
from .worker import Stopped, emit

MODEL = "claude-haiku-5-5"
MAX_CHARS = 3_000_000           # about 750k tokens: more than this isn't sent (Haiku's window is 1M)
BLOCK = 500                     # characters a block grows to before it ends at a line's end
OUTLINES = "outlines"           # in the workspace: the kept outlines, one file per text

SYSTEM = """\
You read one document from a legal matter for a lawyer, who has it open \
beside you. The document is below, cut into numbered blocks: ⟨N⟩ starts \
block N, and <page N> marks where a page starts. Work only from the \
document's words, and answer in the JSON asked for."""

OUTLINE = """\
Make a table of contents for this document, so the lawyer can jump to its parts.

- Where the document has its own headings (titles, numbered sections, \
articles, rules, schedules, exhibits), use them. Each entry is one heading: \
`title` its words with its number ("§ 3", "Rule 12", "Article IV"), shortened if long, `heading` its first words exactly as \
printed (at most ten), and `block` the block they are in. Don't list a table \
of contents or an index the document prints: point at the parts themselves.
- Where it has none (a transcript, an email chain, a long letter, a report \
in paragraphs), divide it by topic, or by message in a chain: `title` says \
what that part is about, in a few words of your own, `heading` is "", and \
`block` is where the part starts.
- `level` 1 for the main parts, 2 and 3 for the parts inside them. Make it \
something a reader can scan: in a long document, the main parts and their \
sections, not every subsection; at most about 150 entries. In document order."""

FIND = """\
The lawyer is looking for: {query}

Find the passages in this document that are what they are looking for, \
the best first, at most 12. For each: `block` the block it starts in, `from` \
its first words exactly as written (five to ten), `to` its last words exactly \
as written (it may run into the next blocks: at most about a page), and `why`: \
what it says that answers, in a few words of your own, without quoting. A \
passage that only uses the same words without answering doesn't count. If \
nothing in the document answers, return no results and say in `note` what it \
does say nearby, or that it doesn't address this; otherwise `note` is ""."""

OUTLINE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["entries"],
    "properties": {"entries": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["level", "title", "heading", "block"],
        "properties": {"level": {"type": "integer", "enum": [1, 2, 3]}, "title": {"type": "string"},
                       "heading": {"type": "string"}, "block": {"type": "integer"}}}}}}
FIND_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["results", "note"],
    "properties": {"note": {"type": "string"}, "results": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["block", "from", "to", "why"],
        "properties": {"block": {"type": "integer"}, "from": {"type": "string"}, "to": {"type": "string"},
                       "why": {"type": "string"}}}}}}


# the same for every task (and in this order), so a document read for one is cached for the next
EFFORT = "low"
TOOLS = [{"name": "outline", "description": "The document's table of contents.", "strict": True,
          "input_schema": OUTLINE_SCHEMA},
         {"name": "find", "description": "The passages that answer what the lawyer is looking for.", "strict": True,
          "input_schema": FIND_SCHEMA}]


class Held(Exception):
    """The privilege screen holds the document back: it isn't sent."""


@dataclass
class Block:
    start: int
    end: int
    page: int


def blocks(text: str, size: int = BLOCK) -> list[Block]:
    """The text in blocks of whole lines: a block ends at a blank line, at a page break (\\f), or at
    the end of the line on which it reached ``size`` characters. Offsets are in characters (code
    points), as locators count them."""
    out, page, start, last = [], 1, None, 0
    for mt in re.finditer(r"[^\n\f]*(?:[\n\f]|$)", text):
        a, b = mt.span()
        if a == b:
            break
        line = text[a:b]
        if line.strip():
            if start is None:
                start, at = a, page
            last = b
            if b - start >= size:
                out.append(Block(start, len(text[start:b].rstrip()) + start, at))
                start = None
        elif start is not None:
            out.append(Block(start, len(text[start:last].rstrip()) + start, at))
            start = None
        if line.endswith("\f"):
            if start is not None:
                out.append(Block(start, len(text[start:b].rstrip()) + start, at))
                start = None
            page += 1
    if start is not None:
        out.append(Block(start, len(text[start:last].rstrip()) + start, at))
    return out


def render(text: str, bl: list[Block]) -> str:
    """The text as the model reads it: each block marked ⟨N⟩, each page's start <page N>."""
    parts, page = [], 0
    for i, b in enumerate(bl, 1):
        if b.page != page:
            page = b.page
            parts.append(f"<page {page}>")
        parts.append(f"⟨{i}⟩ " + text[b.start:b.end].replace("\f", "\n"))
    return "\n".join(parts)


def locate(text: str, a: int, b: int, words: str) -> tuple[int, int] | None:
    """Where ``words`` are in text[a:b], whatever the spacing and case (a line break where the
    words have a space, a hyphen at a line's end). None if they aren't."""
    ws = [w for w in re.split(r"\s+", words.strip().strip("“”\"'…")) if w]
    if not ws:
        return None
    # a word may be broken at a line's end with a hyphen ("Arbi-\ntration"), and a hyphen of its own
    # may end a line ("non-\nparty")
    brk = r"(?:-[ \t]*\n[ \t]*)?"
    word = lambda w: brk.join(r"-\s*" if c == "-" else re.escape(c) for c in w)
    pat = r"\s+".join(word(w) for w in ws)
    mt = re.compile(pat, re.I).search(text, a, b)
    return mt.span() if mt else None


@dataclass
class Reader:
    m: Matter
    doc: str
    layer_id: str | None = None
    model: str = MODEL
    stop: bool = False
    usage: dict = field(default_factory=lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0})

    def __post_init__(self):
        st = self.m.state
        self.doc = self.doc.removeprefix("doc:")
        content = st.documents.get(self.doc)
        if content is None:
            raise ValueError(f"no document {self.doc}")
        layer = st.layer(self.layer_id) if self.layer_id else st.primary_layer(content)
        if layer is None or layer.content != content:
            raise ValueError("no such layer of this document" if self.layer_id else "the document has no text")
        self.layer = layer
        self.text = self.m.objects.get_text(layer.text) or ""
        if not self.text.strip():
            raise ValueError("the document has no text to read")
        if len(self.text) > MAX_CHARS:
            raise ValueError(f"the document is too long for the agent to read whole ({len(self.text):,} characters)")
        why = privscreen.screen(self.m, self.doc)
        if why:
            raise Held("held back for possible privilege (" + privscreen.describe(why) + "): it isn't sent to an agent")
        self.blocks = blocks(self.text)
        self.started = time.monotonic()

    # -- the request -------------------------------------------------------------------------

    def ask(self, task: str, prompt: str) -> dict:
        """One request: the document, the task, and the answer through the task's tool. Every task
        sends the same tools, system, effort and document, in that order, so they share the cache:
        only what comes after the document differs."""
        import anthropic
        key = keys.get("anthropic")
        if not key:
            raise RuntimeError("no Anthropic API key: add one in the launcher (or set ANTHROPIC_API_KEY)")
        client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=300)
        content = [{"type": "text", "text": render(self.text, self.blocks), "cache_control": {"type": "ephemeral"}},
                   {"type": "text", "text": prompt + f"\n\nAnswer by calling `{task}`."}]
        t0 = time.monotonic()
        with client.messages.stream(model=self.model, max_tokens=32000, system=SYSTEM, tools=TOOLS,
                                    output_config={"effort": EFFORT},
                                    messages=[{"role": "user", "content": content}]) as s:
            resp = s.get_final_message()
        self.record(task, resp, time.monotonic() - t0)
        if resp.stop_reason == "refusal":
            raise RuntimeError("the model declined to read this document")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("the answer was too long")
        use = next((b for b in resp.content if b.type == "tool_use" and b.name == task), None)
        if use is None:
            raise RuntimeError("the agent didn't answer")
        return dict(use.input)

    def record(self, task, resp, took):
        u = resp.usage
        n = {"input": u.input_tokens or 0, "output": u.output_tokens or 0,
             "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
             "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0}
        for k, v in n.items():
            self.usage[k] += v
        try:
            from .audit import AuditLog, audit_dir
            AuditLog(audit_dir(self.m)).append(source="worker", kind="model-request", model=self.model, task=task,
                                               doc=self.doc, tokens=n, stop=resp.stop_reason, ms=int(took * 1000),
                                               request_id=getattr(resp, "_request_id", None))
        except OSError:
            pass

    def cost(self) -> float:
        return round(price(self.model, self.usage) or 0.0, 5)

    # -- placing what it names -----------------------------------------------------------------

    def block(self, n) -> Block | None:
        return self.blocks[n - 1] if isinstance(n, int) and 1 <= n <= len(self.blocks) else None

    def span(self, n: int, words: str, ahead: int = 2) -> tuple[int, int] | None:
        """Where ``words`` start in block n (or the next ``ahead`` blocks: a model can be off by one)."""
        b = self.block(n)
        if not b or not words.strip():
            return None
        last = self.blocks[min(len(self.blocks), n + ahead) - 1]
        return locate(self.text, b.start, last.end, words)

    def page_at(self, off: int) -> int:
        return self.text.count("\f", 0, off) + 1

    # -- the tasks -----------------------------------------------------------------------------

    def outline(self) -> dict:
        emit(type="progress", step="reading", blocks=len(self.blocks), chars=len(self.text))
        out = self.ask("outline", OUTLINE)
        entries, seen = [], set()
        for e in out.get("entries") or []:
            b = self.block(e.get("block"))
            title = " ".join(str(e.get("title") or "").split())[:160]
            if not b or not title:
                continue
            at = self.span(e["block"], str(e.get("heading") or ""))
            # the heading's own words, found: from there to its line's end; else the block's first line
            s = at[0] if at else b.start
            end = self.text.find("\n", s, b.end + 400)
            end = at[1] if at and (end < 0 or end < at[1]) else (end if end > s else b.end)
            if s in seen:
                continue
            seen.add(s)
            entries.append({"level": int(e.get("level") or 1), "title": title, "own": bool(at),
                            "start": s, "end": end, "page": self.page_at(s)})
        entries.sort(key=lambda x: x["start"])
        return {"entries": entries}

    def find(self, query: str) -> dict:
        emit(type="progress", step="reading", blocks=len(self.blocks), chars=len(self.text), query=query)
        out = self.ask("find", FIND.format(query=query))
        results = []
        for r in (out.get("results") or [])[:12]:
            b = self.block(r.get("block"))
            if not b:
                continue
            a = self.span(r["block"], str(r.get("from") or ""))
            s = a[0] if a else b.start
            z = locate(self.text, s, min(len(self.text), s + 4000), str(r.get("to") or "")) if r.get("to") else None
            # its last words, found after its first: up to them; else to the end of the block it starts in
            e = z[1] if z and z[1] > s else max(b.end, a[1] if a else b.end)
            results.append({"start": s, "end": e, "page": self.page_at(s), "placed": bool(a),
                            "why": " ".join(str(r.get("why") or "").split())[:240]})
        return {"results": results, "note": " ".join(str(out.get("note") or "").split())[:400]}


# -- kept outlines ------------------------------------------------------------------------------

def outline_path(m: Matter, text_hash: str):
    return m.workspace / OUTLINES / (text_hash.removeprefix("sha256:") + ".json")


def kept_outline(m: Matter, text_hash: str) -> dict | None:
    try:
        return json.loads(outline_path(m, text_hash).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def run(m: Matter, task: str, doc: str, layer: str | None = None, query: str | None = None, again: bool = False) -> dict:
    """The viewer's job: progress and the answer as JSON lines on stdout (worker.emit)."""
    def stop(*_):
        raise Stopped
    before = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        try:
            r = Reader(m, doc, layer)
        except Held as e:
            emit(type="done", state="failed", summary=str(e))
            return {"state": "failed", "error": str(e)}
        emit(type="start", doc=r.doc, layer=r.layer.id, model=r.model, task=task)
        if task == "outline":
            kept = None if again else kept_outline(m, r.layer.text)
            if kept:
                emit(type="done", state="done", kept=True, **kept)
                return kept
            out = {"text": r.layer.text, "layer": r.layer.id, "doc": r.doc, "model": r.model,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **r.outline(), "cost_usd": r.cost()}
            p = outline_path(m, r.layer.text)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
            emit(type="done", state="done", **out)
            return out
        if task == "find":
            q = " ".join(str(query or "").split())[:500]
            if not q:
                raise ValueError("nothing to look for")
            out = {**r.find(q), "query": q, "layer": r.layer.id, "doc": r.doc, "cost_usd": r.cost()}
            emit(type="done", state="done", **out)
            return out
        raise ValueError(f"no task {task!r}")
    except Stopped:
        emit(type="done", state="stopped")
        return {"state": "stopped"}
    except Exception as e:
        emit(type="error", error=f"{e}")
        raise
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)
