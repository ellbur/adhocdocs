"""The gallery (docs/GALLERY.md): kinds of report to offer the user, each a recipe.

A recipe is a directory, like an agent skill:

``RECIPE.md``   front matter (``title``, ``blurb``: the line on its card, ``order``)
                and the instructions: when it fits, what to gather, the plan it takes
``icon.svg``    the picture on its card (shapes only: the viewer removes anything else)
``build.py``    ``build(g, plan)``, which makes the report from a plan with a
                :class:`Builder`. A recipe without one is its instructions (a map)

The plan is JSON the agent writes: its own words (what happened, why it
matters) and **passages**, which say where a document's words are and never
what they are. A passage is a row as ``page ref add --batch`` takes it:
``{"in": DOC, "from": "roughly its first words", "to": …}``, ``{"loc": …}``,
``{"in", "words"}``… The builder finds each one in the store and writes
references, so a report from any recipe, customized or not, is an ordinary
literate page or list file: quotations are the documents' own, and a passage
that isn't found stops the build. Nothing here can put words in a quotation.

Recipes come from here (``recipes/``) and from the matter
(``workspace/gallery/NAME/``), where the agent customizes a copy or writes a
new one. The matter's wins over one of the same name. Showing the gallery
reads recipes' text and pictures and never runs their code, since the viewer
also shows it on the host.
"""

import base64
import html
import importlib.util
import json
import re
import shutil
from pathlib import Path

import yaml

from .. import lists, literate, locators, pages, worksheet
from ..matter import Matter

SHIPPED = Path(__file__).parent / "recipes"
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_FILE = 200_000


class GalleryError(ValueError):
    pass


class Unclear(GalleryError):
    """Passages that weren't found, or could be several: ``problems`` has each with its candidates."""
    def __init__(self, problems):
        super().__init__(f"{len(problems)} passage{'s' * (len(problems) != 1)} not found, or not clearly one: nothing was written")
        self.problems = problems


# -- the recipes ---------------------------------------------------------------------------------

def _own(m: Matter) -> Path:
    return m.workspace / "gallery"


def _read(d: Path, name: str) -> str:
    """A recipe's file. The matter's recipes are the agent's to write and the host reads them too
    (to show the gallery), so a link out of the recipe's directory isn't followed."""
    p = d / name
    if d.is_symlink() or p.is_symlink() or not p.resolve().is_relative_to(d.resolve()) or p.stat().st_size > MAX_FILE:
        raise GalleryError(f"{p}: a recipe's files are plain files in its own directory")
    return p.read_text(encoding="utf-8")


def load(d: Path) -> dict:
    text = _read(d, "RECIPE.md")
    fm = pages.FRONT.match(text)
    try:
        meta = (yaml.safe_load(fm.group(1)) if fm else None) or {}
    except yaml.YAMLError as e:
        raise GalleryError(f"{d.name}/RECIPE.md: {e}")
    if not isinstance(meta, dict) or not meta.get("title") or not meta.get("blurb"):
        raise GalleryError(f"{d.name}/RECIPE.md needs a title and a blurb in its front matter")
    order = meta.get("order")
    return {"name": d.name, "title": str(meta["title"]), "blurb": str(meta["blurb"]),
            "order": order if isinstance(order, (int, float)) else 1000, "dir": d, "text": text[fm.end():].strip() + "\n",
            "code": (d / "build.py").is_file()}


def recipes(m: Matter) -> tuple[dict[str, dict], list[dict]]:
    """name -> recipe, in the gallery's order, and the matter's recipes that can't be read, with why."""
    found, bad = {}, []
    for base, made in ((SHIPPED, "adhocdocs"), (_own(m), "this matter")):
        if base.is_symlink() or not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            if not NAME.match(d.name) or not (d / "RECIPE.md").exists():
                continue
            try:
                found[d.name] = {**load(d), "from": made}
            except (GalleryError, OSError, UnicodeDecodeError) as e:
                bad.append({"name": d.name, "error": str(e)})
    return dict(sorted(found.items(), key=lambda kv: (kv[1]["order"], kv[0]))), bad


def get(m: Matter, name: str) -> dict:
    found, bad = recipes(m)
    if name in found:
        return found[name]
    why = next((b["error"] for b in bad if b["name"] == name), None)
    raise GalleryError(why or f"no recipe {name!r}: there are " + ", ".join(found))


def copy(m: Matter, name: str, new: str | None = None) -> dict:
    """A copy of a recipe in the matter, to customize (under its own name, it replaces the original here)."""
    r, new = get(m, name), new or name
    if not NAME.match(new):
        raise GalleryError(f"bad name {new!r}: use lowercase letters, digits and hyphens")
    dest = _own(m) / new
    if dest.exists():
        raise GalleryError(f"{dest} exists: edit it, or give the copy another name")
    shutil.copytree(r["dir"], dest, ignore=shutil.ignore_patterns("__pycache__"))
    return {"recipe": new, "dir": str(dest), "files": sorted(f.name for f in dest.iterdir())}


# -- the pane -------------------------------------------------------------------------------------

def card_html(r: dict, about: str | None, why: str | None = None) -> str:
    try:
        icon = _read(r["dir"], "icon.svg")
    except (OSError, GalleryError, UnicodeDecodeError):
        icon = ""
    e = html.escape
    return (f'<button type="button" class="adhoc-recipe" data-recipe="{e(r["name"])}" data-title="{e(r["title"])}"'
            + (f' data-about="{e(about)}"' if about else "") + ">"
            f'<span class="ar-icon">{icon}</span><span class="ar-title">{e(r["title"])}</span>'
            f'<span class="ar-blurb">{e(r["blurb"])}</span>'
            + (f'<span class="ar-why">{e(why)}</span>' if why else "")
            + ('<span class="ar-own">made for this matter</span>' if r["from"] == "this matter" else "") + "</button>")


def pane_html(m: Matter, picks=(), about: str | None = None, whys: dict | None = None) -> dict:
    """The gallery as a pane's files. ``picks``: the recipes that suit this report, first."""
    found, _ = recipes(m)
    for n in [*picks, *(whys or {})]:
        get(m, n)
    picks = list(dict.fromkeys(picks))
    grid = lambda names: '<div class="adhoc-gallery">' + "".join(
        card_html(found[n], about, (whys or {}).get(n)) for n in names) + "</div>"
    out = [f"<h2>What kind of report{' about ' + html.escape(about) if about else ''}?</h2>",
           '<p class="adhoc-query">Click one, then ask your agent for “this one”, with anything you want done differently. '
           "Every quotation in it will be the documents’ own words.</p>"]
    rest = [n for n in found if n not in picks]
    if picks:
        out += ["<h3>Suggested for this</h3>", grid(picks)]
        if rest:
            out.append("<h3>The rest of the gallery</h3>")
    out.append(grid(rest) if rest else "")
    return {"index.html": base64.b64encode("\n".join(out).encode()).decode()}


# -- building ------------------------------------------------------------------------------------

class Builder:
    """What a recipe's ``build(g, plan)`` makes its report with: a page's prose and its references,
    and lists. Passages are found as they're used, and nothing is written until all of them are."""

    def __init__(self, m: Matter, out: Path):
        self.m, self.out = m, Path(out)
        self.stem = self.out.name.removesuffix(".md").removesuffix(".list.jsonl")
        self.meta, self.parts, self.refs, self.later = {}, [], [], []
        self.lists, self.sheets, self.problems, self.show, self.found = {}, {}, [], [], {}

    # passages

    def find(self, passage) -> list | None:
        """A passage's locators, or None (and a problem noted) when it isn't clear which it is."""
        key = json.dumps(passage, sort_keys=True)
        if key in self.found:                       # used again (in a list too, or its date): found once
            return self.found[key]
        row = {"loc": passage} if isinstance(passage, str) else dict(passage)
        try:
            locs, res = pages.locate(self.m, row)
        except KeyError as e:
            locs, res = None, {"error": f"a passage needs {e} (or loc, words, or start and end)"}
        except (pages.PageError, ValueError) as e:
            locs, res = None, {"error": str(e)}
        if locs is None:
            self.problems.append({"passage": passage, **{k: v for k, v in res.items() if k != "loc"}})
        self.found[key] = locs
        return locs

    def loc(self, passage) -> str | None:
        """One locator for a list's item."""
        locs = self.find(passage)
        if not locs:
            return None
        return locs[0] if isinstance(locs[0], str) else locators.format(locs[0])

    def doc(self, passage) -> str | None:
        locs = self.find(passage)
        return self.m.state.follow(locators.parse(locs[0], self.m.objects)["doc"]) if locs else None

    def day(self, passage) -> str | None:
        """The day of the document a passage is in, from its metadata (YYYY-MM-DD)."""
        doc = self.doc(passage)
        h = self.m.state.metadata.get(doc) if doc else None
        return ((self.m.objects.get_object(h) if h else {}).get("date") or "")[:10] or None

    def ref(self, passage) -> str:
        """A reference to a passage: its id, for ``:cite{#id}`` or ``[text](ref:id)``."""
        rid = f"r{len(self.refs) + 1}"
        self.refs.append((rid, self.find(passage)))
        return rid

    def quote(self, passage, **opts) -> str:
        """An inline quotation, for a sentence or a table's cell."""
        return f":q{{#{self.ref(passage)}{_opts(opts)}}}"

    # a page

    def title(self, title: str, **meta):
        """The page's title and front matter (``wide=True`` for a page of tables)."""
        self.meta = {"title": title, **meta}

    def heading(self, text: str, level=2):
        self.parts.append("#" * level + " " + " ".join(text.split()))

    def text(self, text: str | None):
        if text:
            self.parts.append(text.strip())

    def block(self, passage, **opts):
        """A block quotation (``as_="image", highlight="yes"``: a picture of the page)."""
        self.parts.append(f"::q{{#{self.ref(passage)}{_opts(opts)}}}")

    def table(self, head: list[str], rows: list[list[str]]):
        cell = lambda s: " ".join(str(s or "").split()).replace("|", "\\|")
        line = lambda row: "| " + " | ".join(cell(c) for c in row) + " |"
        self.parts.append("\n".join([line(head), line(["---"] * len(head)), *map(line, rows)]))

    def checked(self, query: str, note: str | None = None, absent=True) -> str:
        """The search a statement was checked against, as a badge that opens to it (``page help
        checks``); ``absent``: the statement is that something isn't there."""
        rid = f"s{len(self.later) + 1}"
        self.later.append(lambda path: pages.add_search_ref(self.m, path, rid, query, note=note, absent=absent))
        return f":checked{{#{rid}}}"

    def cluster(self, title: str, text: str, name: str):
        """A card with a title, a description and a list's documents (``self.list(name, …)``)."""
        rid = f"c{len(self.later) + 1}"
        self.later.append(lambda path: pages.add_list_ref(self.m, path, rid, self.list_path(name)))
        self.parts.append(f':::cluster{{#{rid} title="{" ".join(title.split()).replace(chr(34), chr(39)).replace("}", ")")}"}}\n{text.strip()}\n:::')

    # a worksheet

    def worksheet(self, plan: dict) -> str:
        """Arithmetic on numbers in documents (worksheet.py): its reference's id, for
        ``::worksheet{#id}``, ``::worksheet{#id as=pages}`` and ``:calc{#id of=NAME}``."""
        rid = f"w{len(self.later) + 1}"
        base = self.m.workspace / "worksheets"
        if Path.cwd().resolve() == self.m.workspace.resolve():
            base = Path("worksheets")
        path = base / f"{self.stem}{'-' + rid if self.sheets else ''}.worksheet.json"
        try:
            self.sheets[path] = worksheet.build(self.m, plan)
        except worksheet.Unclear as e:
            self.sheets[path] = None
            self.problems += e.problems
        self.later.append(lambda page: pages.add_worksheet_ref(self.m, page, rid, str(path.resolve())))
        return rid

    # lists

    def list_path(self, name: str = "") -> Path:
        base = self.m.workspace / "lists"
        if Path.cwd().resolve() == self.m.workspace.resolve():
            base = Path("lists")                    # as the agent, in the workspace, would name it
        return base / f"{self.stem}{'-' + name if name else ''}.list.jsonl"

    def list(self, name: str, title: str, items: list[dict], **header):
        """A list file, ``lists/<report>-<name>.list.jsonl``: items of ``loc``, ``group``, ``fields``."""
        head, _ = lists.new(title, [], made_by="gallery")
        self.lists[self.list_path(name)] = ({**head, **header}, items)

    def search(self, query: str | None = None, where: str | None = None, limit: int | None = None) -> list[dict]:
        """A keyword search's documents (every one, without a query), as a list's items."""
        from ..search import Options, Searcher
        s = Searcher(self.m, Options(where=where))
        header, items = s.finish(*(s.keyword(query) if query else s.all()))
        return [{"loc": it["loc"]} for it in items[:limit]]

    # writing

    def write(self, replace=False) -> dict:
        if self.problems:
            raise Unclear(self.problems)
        if not self.parts and not self.lists:
            raise GalleryError("the plan has nothing to show")
        targets = [*([self.out] if self.parts else []), *self.lists, *self.sheets]
        there = [str(p) for p in targets if p.exists()]
        if there and not replace:
            raise GalleryError(f"{', '.join(there)} exists: pass --replace, or give another -o")
        for p, (header, items) in self.lists.items():
            p.parent.mkdir(parents=True, exist_ok=True)
            lists.write(p, header, items)
        for p, data in self.sheets.items():
            worksheet.save(p, data)
        result = {"lists": [str(p) for p in self.lists]} if self.lists else {}
        if self.parts:
            self.out.parent.mkdir(parents=True, exist_ok=True)
            front = "---\n" + yaml.safe_dump(self.meta, allow_unicode=True, sort_keys=False) + "---\n\n" if self.meta else ""
            draft = self.out.with_name(f".{self.out.name}.building")      # whole, or not there at all
            try:
                draft.write_text(front + "\n\n".join(self.parts) + "\n", encoding="utf-8", newline="\n")
                for rid, locs in self.refs:
                    pages.add_ref(self.m, draft, rid, locs)
                for add in self.later:
                    add(draft)
                results = pages.Page(self.m, draft).check()
                draft.replace(self.out)
            finally:
                draft.unlink(missing_ok=True)
            result = {"page": str(self.out), **literate.summary(results), "problems": literate.problems(results), **result,
                      **({"worksheets": [str(p) for p in self.sheets]} if self.sheets else {})}
            self.show.insert(0, f"page view {self.out}")
        return {**result, "show": self.show}


def _opts(opts: dict) -> str:
    return "".join(f" {k.rstrip('_')}={v}" for k, v in opts.items())


def build(m: Matter, name: str, plan: dict, out: Path, replace=False) -> dict:
    """Run a recipe on a plan. In the session only: a matter's recipe is the agent's code."""
    r = get(m, name)
    if not r["code"]:
        raise GalleryError(f"{name} has no code to run: follow its instructions (gallery show {name})")
    if not isinstance(plan, dict):
        raise GalleryError("a plan is a JSON object")
    spec = importlib.util.spec_from_file_location("gallery_recipe_" + name.replace("-", "_"), r["dir"] / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    g = Builder(m, out)
    try:
        mod.build(g, plan)
    except KeyError as e:
        raise GalleryError(f"the plan needs {e}: gallery show {name} says what goes in it")
    return {"recipe": name, **g.write(replace)}
