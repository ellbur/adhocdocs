"""Talking to the viewer, and making its list panes.

The viewer (``viewer/``, a native program) runs on the host, launched by
``adhoc view``; the ``view`` CLI is a thin client for its API on a Unix
socket. :func:`list_html` renders a list file as static HTML for a list
pane: rows are ``data-locator`` elements in a ``data-sequence``, and the
``tags`` and ``notes`` columns are filled in live by the viewer.
"""

import base64
import hashlib
import html
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import endpoint, lists, locators
from .matter import Matter
from .portable import WINDOWS, runtime_dir, spawn

MAX_SOCKET_PATH = 100
ROWS_PER_PAGE = 500
REPO = Path(__file__).resolve().parents[2]


def socket_path(m: Matter) -> Path:
    """The same rule as the viewer's: ``$ADHOC_VIEW_SOCKET``, else
    ``<matter>/run/viewer.sock``, else a per-matter path in the runtime dir."""
    if os.environ.get("ADHOC_VIEW_SOCKET"):
        return Path(os.environ["ADHOC_VIEW_SOCKET"])
    p = m.root / "run" / "viewer.sock"
    if len(str(p)) <= MAX_SOCKET_PATH:
        return p
    return runtime_dir() / "adhocdocs" / hashlib.sha256(str(m.root).encode()).hexdigest()[:16] / "viewer.sock"


class NotRunning(Exception):
    pass


class ViewerError(Exception):
    pass


class _Conn(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=30)
        self._path = path

    def connect(self):
        self.sock = endpoint.connect(self._path, 30)


def command(m: Matter, cmd: dict) -> dict:
    path = socket_path(m)
    conn = _Conn(path)
    try:
        conn.request("POST", "/command", json.dumps(cmd), {"Content-Type": "application/json"})
        out = json.loads(conn.getresponse().read())
    except (FileNotFoundError, ConnectionRefusedError):
        raise NotRunning("the viewer isn't running; it is started on the host (adhoc view), so ask the user")
    finally:
        conn.close()
    if "error" in out:
        raise ViewerError(out["error"])
    return out


# -- loose files ---------------------------------------------------------------------------------
# Files the user hands Claude (dropped on the viewer, or its terminal) and
# files Claude hands back: plain files in ``workspace/files/``, not discovery
# documents (not ingested, no IDs, not synced or tracked). The viewer's Files
# pane shows both folders and does the copying in and saving out
# (viewer/src/files.rs).

LOOSE = "files"


def loose_dir(m: Matter, kind: str) -> Path:
    return m.workspace / LOOSE / kind


def _unique(d: Path, name: str) -> Path:
    p = d / name
    stem, ext = (name[:name.rindex(".")], name[name.rindex("."):]) if "." in name.lstrip(".") else (name, "")
    n = 2
    while p.exists() or p.is_symlink():
        p = d / f"{stem} ({n}){ext}"
        n += 1
    return p


def deliver(m: Matter, paths, note: str | None = None) -> list[dict]:
    """Copy files (or folders) into ``files/from-claude/`` for the user,
    never over one there, and keep the note on each. A file already there is
    left where it is. Returns ``[{name, path}]``."""
    d = loose_dir(m, "from-claude")
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for p in map(Path, paths):
        if not p.exists():
            raise FileNotFoundError(f"no file {p}")
        if p.resolve().parent == d.resolve():
            dest = p.resolve()
        else:
            name = p.resolve().name
            dest = _unique(d, name)
            tmp = d / f".adding-{os.getpid()}-{name}"
            (shutil.copytree(p, tmp, symlinks=True) if p.is_dir() else shutil.copyfile(p, tmp))
            tmp.rename(dest)           # whole, or not there at all
        out.append({"name": dest.name, "path": str(dest)})
    if note:
        nf = d / ".notes.json"
        try:
            notes = json.loads(nf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            notes = {}
        notes.update({x["name"]: note for x in out})
        nf.write_text(json.dumps(notes, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def files_of(path: Path) -> dict:
    """A pane's files, base64: one HTML file, or a directory bundle."""
    path = Path(path)
    if path.is_dir():
        found = {str(f.relative_to(path)): f for f in path.rglob("*") if f.is_file()}
        if "index.html" not in found:
            raise ViewerError(f"{path} has no index.html")
    else:
        found = {"index.html": path}
    return {k: base64.b64encode(f.read_bytes()).decode() for k, f in found.items()}


# -- lists ---------------------------------------------------------------------------------

def _cell(col: str, item: dict, row: dict, loc: str) -> str:
    fields = item.get("fields") or {}
    if col in fields:
        v = fields[col]
    elif col == "tags":
        return f'<span data-tags="{html.escape(loc)}"></span>'
    elif col == "notes":
        return f'<span data-notes="{html.escape(loc)}"></span>'
    elif col == "id":
        v = locators.parse(loc)["doc"][7:17]
    elif col == "date":
        v = (row.get("date") or "")[:10]
    elif col == "snippet" and "char" in (locators.parse(item["loc"]).get("select") or {}):
        return f'<span data-snippet="{html.escape(loc)}" data-context="60"></span>'
    else:
        v = row.get(col)
    if isinstance(v, list):
        v = ", ".join(str(x) for x in v)
    return html.escape("" if v is None else str(v))


def list_html(m: Matter, path) -> tuple[dict, list[str]]:
    """(files, sequence): an HTML bundle for a list pane, split into pages of
    ROWS_PER_PAGE rows, and every row's locator in order. ``path`` is a list
    file, or its ``(header, items)``."""
    from .index import open_index
    header, items = path if isinstance(path, tuple) else lists.read(path)
    fx = open_index(m, "fields")
    fx.update()
    rows = fx.rows()
    columns = header.get("columns") or lists.DEFAULT_COLUMNS
    flat = []
    for it in items:
        flat.append((it, False))
        flat += [(c, True) for c in it.get("children", [])]
    sequence = []
    for it, _ in flat:
        loc = it["loc"] if isinstance(it["loc"], str) else locators.format(it["loc"])
        sequence.append(loc)
    pages = [flat[i:i + ROWS_PER_PAGE] for i in range(0, len(flat), ROWS_PER_PAGE)] or [[]]
    files = {}
    title = html.escape(header.get("title") or (Path(path).stem if not isinstance(path, tuple) else "List"))
    note = header.get("query") or ""
    for n, page in enumerate(pages):
        out = [f"<h2>{title}</h2>"]
        if note:
            out.append(f'<p class="adhoc-query">{html.escape(str(note))} · {len(items)} items</p>')
        if header.get("unofficial"):         # interp search --list: places in Claude's readings
            out.append('<p class="adhoc-interp-label">Interpretation by your agent, not the documents’ own content. '
                       'Each row opens the evidence its reading points at; quote that, not the row.</p>')
        nav = []
        if n > 0:
            nav.append(f'<a href="{"index" if n == 1 else f"page{n}"}.html">← rows {(n - 1) * ROWS_PER_PAGE + 1}–{n * ROWS_PER_PAGE}</a>')
        if n < len(pages) - 1:
            nav.append(f'<a href="page{n + 2}.html">rows {(n + 1) * ROWS_PER_PAGE + 1}– →</a>')
        out.append(f'<p>{" · ".join(nav)}</p>' if nav else "")
        out.append('<table class="adhoc-list"><thead><tr>' + "".join(f"<th>{html.escape(c)}</th>" for c in columns) + "</tr></thead>")
        out.append("<tbody data-sequence>")
        group = None
        for it, child in page:
            if not child and it.get("group") and it["group"] != group:
                group = it["group"]
                count = sum(1 for x in items if x.get("group") == group)
                out.append(f'<tr class="group"><td colspan="{len(columns)}">{html.escape(group)} ({count})</td></tr>')
            loc = it["loc"] if isinstance(it["loc"], str) else locators.format(it["loc"])
            row = rows.get(locators.parse(loc)["doc"], {})
            cls = ' class="child"' if child else ""
            out.append(f'<tr{cls} data-locator="{html.escape(loc)}">' + "".join(f"<td>{_cell(c, it, row, loc)}</td>" for c in columns) + "</tr>")
        out.append("</tbody></table>")
        files["index.html" if n == 0 else f"page{n + 1}.html"] = base64.b64encode("\n".join(out).encode()).decode()
    return files, sequence


# -- launching (host side) -------------------------------------------------------------------

VIEWER_SOURCES = ("src", "shell", "Cargo.toml", "Cargo.lock", "rust-toolchain.toml")


def _newest_source_mtime(viewer_dir: Path) -> float:
    newest = 0.0
    for name in VIEWER_SOURCES:
        p = viewer_dir / name
        if p.is_file():
            newest = max(newest, p.stat().st_mtime)
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    newest = max(newest, f.stat().st_mtime)
    return newest


def _rebuild_viewer(viewer_dir: Path, release: Path) -> bool:
    """``cargo build --release``, its output on stderr (stdout may be a
    JSON reply). False if cargo is missing or the build fails."""
    if not shutil.which("cargo"):
        return False
    print("the viewer is older than its source: rebuilding it (cargo build --release in viewer/)",
          file=sys.stderr, flush=True)
    r = subprocess.run(["cargo", "build", "--release"], cwd=viewer_dir, stdout=sys.stderr)
    if r.returncode != 0 or not release.exists():
        return False
    # cargo leaves the binary alone when nothing it builds from changed (a
    # stray file in shell/, say): mark it current so this isn't tried every launch
    release.touch()
    return True


def viewer_binary() -> str:
    """The viewer to run: ``$ADHOC_VIEWER_BIN``, else this repo's build
    (rebuilt first if its source has changed since, e.g. after a pull),
    else one on PATH."""
    if os.environ.get("ADHOC_VIEWER_BIN"):
        return os.environ["ADHOC_VIEWER_BIN"]
    exe = "adhoc-viewer.exe" if WINDOWS else "adhoc-viewer"
    viewer_dir = REPO / "viewer"
    release = viewer_dir / "target" / "release" / exe
    for profile in ("release", "debug"):
        p = viewer_dir / "target" / profile / exe
        if p.exists():
            if p.stat().st_mtime >= _newest_source_mtime(viewer_dir):
                return str(p)
            if _rebuild_viewer(viewer_dir, release):
                return str(release)
            print(f"warning: {p} is older than the viewer's source and couldn't be rebuilt; "
                  "using it anyway (`uv run adhoc setup` rebuilds it)", file=sys.stderr, flush=True)
            return str(p)
    found = shutil.which("adhoc-viewer")
    if found:
        return found
    raise NotRunning("adhoc-viewer not found: build it with `uv run adhoc setup`, or set ADHOC_VIEWER_BIN")


def annotate_command() -> str:
    """How the viewer runs this Python's ``adhoc`` to write the user's
    annotations: a JSON list, since the path may have spaces (on Windows, often)."""
    return json.dumps([sys.executable, "-m", "adhocdocs.cli", "adhoc"])


def launch(m: Matter, user: str, wait=False):
    """Start the viewer for this matter. This is part of connecting a matter,
    done by the user on the host; nothing in the container can do it."""
    cmd = [viewer_binary(), "--matter", str(m.root), "--user", user,
           "--annotate", annotate_command()]
    if wait:
        return subprocess.call(cmd)
    (m.root / "run").mkdir(exist_ok=True)
    return spawn(cmd, m.root / "run" / "viewer.log").pid


# -- services ------------------------------------------------------------------------------------

def service_socket(m: Matter, name: str) -> Path:
    """Services listen next to the viewer's socket: the directory the
    session shares with the host."""
    return socket_path(m).parent / f"svc-{name}.sock"


def serve(m: Matter, name: str, command: list[str]):
    """Answer a pane's ``<form action="svc:NAME">``: for each submission, run
    ``command`` with ``{"form", "selection", "pane"}`` as JSON on stdin; its
    stdout is the pane's new HTML. Runs until interrupted."""
    import re
    from http.server import BaseHTTPRequestHandler
    if not re.fullmatch(r"[a-z0-9-]+", name):
        raise ViewerError("service names are lowercase letters, digits and hyphens")
    path = service_socket(m, name)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            r = subprocess.run(command, input=body, capture_output=True, timeout=55)
            ok = r.returncode == 0
            data = r.stdout if ok else (r.stderr or b"failed")
            self.send_response(200 if ok else 500)
            self.send_header("Content-Type", "text/html; charset=utf-8" if ok else "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    # In the session: a Unix socket the viewer reaches (through the bridge on Windows and macOS).
    with endpoint.http_server(path, Handler, "service", mode=0o660) as srv:
        print(json.dumps({"serving": name, "socket": str(path)}), file=sys.stderr, flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


# -- panes the viewer opens itself -----------------------------------------------------------------
# The overview's rows open what they name without asking Claude (#111): the viewer runs
# `adhoc open-pane WHAT REF` on the host, which draws it as Claude's `view` commands would.

class OpenError(Exception):
    pass


def _in_matter(m: Matter, ref: str) -> Path:
    """A work-product file the overview listed: under workspace/ or work/ (published), nowhere else."""
    p = (m.root / ref).resolve()
    for base in (m.root / "workspace", m.root / "work"):
        b = base.resolve()
        if p == b or b in p.parents:
            if not p.is_file():
                raise OpenError(f"{ref} isn't there any more")
            return p
    raise OpenError(f"{ref} isn't work product in this matter")


def _search_list(m: Matter, title: str, *, tags=(), where=None, query=None) -> dict:
    from .search import Options, Searcher, to_list
    s = Searcher(m, Options(tags=list(tags), where=where))
    header, items = s.keyword(query) if query else s.all()
    header, items = s.finish(header, items)
    rows = to_list(header, items, "doc")
    # the line under the title says what was asked for, not "all"
    asked = " ".join([*(f"tag:{t}" for t in tags), *([where] if where else []), *([query] if query else [])])
    head = {**rows[0], "title": title, "query": asked or "every document"}
    files, sequence = list_html(m, (head, rows[1:]))
    return {"kind": "list", "files": files, "sequence": sequence, "title": title, "preview": True}


def about(m: Matter, ref: str, by: str = "user") -> tuple[str, str]:
    """(map, room): where to explore an entity or person (``entity:ID``, ``person:ADDRESS``) from (#113).
    The latest changed map with a room for it, or else a new map about it, ``about-NAME``."""
    from . import explore
    by = "user:" + re.sub(r"^(user:)+", "", by)     # the viewer's user, however often it says "user:"
    try:
        want = explore.describe(explore.Ctx(m, by), ref)
    except (explore.ExploreError, KeyError) as e:
        raise OpenError(str(e).strip('"'))
    names = sorted(explore.names(m), key=lambda n: explore.path_of(m, n).stat().st_mtime, reverse=True)
    for name in names:
        _, rooms = explore.load(m, name)
        for rid, r in rooms.items():
            if r.get("ref") == want["ref"]:
                return name, rid
    base = "about-" + explore._slug(want["title"], 40)
    name = next(n for n in (base if i == 1 else f"{base}-{i}" for i in range(1, 1000)) if n not in names)
    # the map is named for them; its lobby stays "Where to start", not their name twice over
    header, rooms = explore.new(m, name, [ref], by=by)
    explore.save(m, name, {**header, "title": want["title"]}, rooms)
    return name, next(rid for rid, r in rooms.items() if r.get("ref") == want["ref"])


def explore_from(m: Matter, ref: str, by: str = "user") -> tuple[str, str]:
    """(map, room): a map that starts from a document (or anything else a map can have a room
    for), as the document view's Explore button opens it (#134). The map made from it before, if
    there is one, else a new one, ``from-NAME``, with the room explored."""
    from . import explore
    by = "user:" + re.sub(r"^(user:)+", "", by)
    try:
        want = explore.describe(explore.Ctx(m, by), ref)
    except (explore.ExploreError, KeyError) as e:
        raise OpenError(str(e).strip('"'))
    for name in sorted(explore.names(m), key=lambda n: explore.path_of(m, n).stat().st_mtime, reverse=True):
        header, rooms = explore.load(m, name)
        if header.get("from") == want["ref"] and want["room"] in rooms:
            return name, want["room"]
    name = explore.free_name(m, "from-" + explore._slug(want["title"], 40))
    header, rooms = explore.new(m, name, [ref], by=by)
    explore.save(m, name, {**header, "title": want["title"], "from": want["ref"]}, rooms)
    return name, next(rid for rid, r in rooms.items() if r.get("ref") == want["ref"])


def pane_for(m: Matter, what: str, ref: str, by: str = "user") -> dict:
    """{kind, files, title, sequence?, preview?}: what an overview row names, drawn for a pane.

    page FILE, list FILE      a literate page or list file (FILE: under workspace/ or work/)
    tagged TAG                the documents tagged TAG
    docs FIELD:VALUE          the documents with that kind: or custodian: (docs all: every one, by date)
    search QUERY              a keyword search's documents (a name the entity index suggested)
    map NAME                  an explore map (workspace/explore/NAME.map.jsonl), at its lobby
    about REF                 an entity or person (entity:ID, person:ADDRESS) in a map: see about()
    from REF                  a map that starts from a document: see explore_from()
    gallery all               the kinds of report the agent can build, to choose from (gallery/)
    branch MAP/ROOM           a new map from a room of another, in a tab of its own (explore.branch)
    """
    if what == "page":
        from . import pages
        page = pages.Page(m, str(_in_matter(m, ref)))
        html_doc, _ = pages.render(page, standalone=True, images="files")
        files = {"index.html": base64.b64encode(html_doc.encode()).decode(),
                 **{name: base64.b64encode(png).decode() for name, png in page.images.items()}}
        # the overview names a page by its first heading when it has no title of its own: so does its pane
        heading = re.search(r"^# (.+)$", page.source, re.M)
        return {"kind": "page", "files": files,
                "title": page.meta.get("title") or (heading[1].strip() if heading else Path(ref).stem)}
    if what == "list":
        p = _in_matter(m, ref)
        files, sequence = list_html(m, p)
        header, _ = lists.read(p)
        return {"kind": "list", "files": files, "sequence": sequence, "preview": True,
                "title": header.get("title") or Path(ref).name.removesuffix(".list.jsonl")}
    if what in ("map", "about", "from", "branch"):
        from . import explore
        if what == "branch":
            old, _, rid = ref.partition("/")
            try:
                name, room = explore.branch(m, old, rid, "user:" + re.sub(r"^(user:)+", "", by))
            except explore.ExploreError as e:
                raise OpenError(str(e))
        else:
            name, room = {"map": lambda: (ref, None), "about": lambda: about(m, ref, by),
                          "from": lambda: explore_from(m, ref, by)}[what]()
        if name not in explore.names(m):
            raise OpenError(f"there's no map {name!r}")
        header, rooms = explore.load(m, name)
        return {"kind": "explore", "files": explore.render(header, rooms), "preview": True,
                "title": header.get("title") or name, "map": name, "room": room}
    if what == "gallery":
        from . import gallery
        return {"kind": "gallery", "files": gallery.pane_html(m), "title": "Report gallery"}
    if what == "tagged":
        return _search_list(m, f"Tagged {ref}", tags=[ref])
    if what == "docs" and ref == "all":
        return _search_list(m, "All the documents, by date")
    if what == "docs":
        field, _, value = ref.partition(":")
        if field not in ("kind", "custodian") or not re.fullmatch(r"[\w.@+-]+", value):
            raise OpenError(f"docs takes kind:VALUE or custodian:VALUE, not {ref!r}")
        return _search_list(m, f"{value} documents" if field == "kind" else f"{value}'s documents",
                            where=f"{field}:{value}")
    if what == "search":
        return _search_list(m, f"Documents that mention {ref}", query=f'"{ref}"')
    raise OpenError(f"nothing to open as {what!r}")


# -- shown in the chat (#129) ---------------------------------------------------------------------
# `view list|timeline|graph|pane --inline`, in an OpenCode session: what would be a pane is kept in
# workspace/chat/inline/ID.json, and the command prints {"inline": ID}. The chat (viewer/shell/chat.js)
# sees that in the command's output and draws it there, below the command: when the command ends,
# and again when the conversation is opened later. The viewer reads the file (main.rs: chat-inline)
# and sanitizes its HTML as it does a pane's.

INLINE_DIR = "chat/inline"
INLINE_ID = re.compile(r"^i_[0-9a-f]{16}$")


def save_inline(m, c: dict) -> dict:
    import secrets
    keep = {k: c[k] for k in ("kind", "title", "files", "sequence", "source") if c.get(k) is not None}
    keep.setdefault("kind", "custom")
    iid = "i_" + secrets.token_hex(8)
    d = m.workspace / INLINE_DIR
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{iid}.json").write_text(json.dumps(keep), encoding="utf-8")
    return {"inline": iid, "kind": keep["kind"], **({"title": keep["title"]} if keep.get("title") else {}),
            "shown": "in the chat, below this command, where the user sees it: say what it shows "
                     "in a sentence or two, not item by item"}
