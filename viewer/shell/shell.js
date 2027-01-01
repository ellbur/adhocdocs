// The viewer's own code. It is the only script that runs in the viewer:
// presentations, pages, lists and Claude's panes are sanitized when they
// arrive and served with `script-src 'none'`, and this code reaches into
// their frames to read selections and carry out their declarative
// attributes. (A sandboxed iframe would block scripts too, but WebKit then
// also refuses to run this code's event listeners on the frame.)
//
// Offsets are Unicode code points into layer text, as everywhere else.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null) e.setAttribute(k, v);
  }
  for (const k of kids) e.append(k);
  return e;
};
const cpLen = (s) => { let n = 0; for (const _ of s) n++; return n; };
const MAX_GRID_ROWS = 3000;
const colName = (i) => { let s = ""; for (i++; i; i = Math.floor((i - 1) / 26)) s = String.fromCharCode(65 + ((i - 1) % 26)) + s; return s; };
const colIndex = (letters) => [...letters].reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0) - 1;
// "B2:D10" -> {r0, c0, r1, c1}, 0-based and inclusive
function parseCells(spec) {
  const ends = String(spec).toUpperCase().split(":").map((x) => /^([A-Z]{1,3})([1-9]\d*)$/.exec(x));
  if (!ends.length || ends.length > 2 || ends.some((m) => !m)) return null;
  const [a, b = a] = ends.map((m) => [Number(m[2]) - 1, colIndex(m[1])]);
  return { r0: Math.min(a[0], b[0]), r1: Math.max(a[0], b[0]), c0: Math.min(a[1], b[1]), c1: Math.max(a[1], b[1]) };
}
const BUILTIN_KEYS = new Set(["j", "k", "m", "t", "v", "f", "F", "N", "e", "E", "[", "]", " ", "Tab", "Enter", "Escape", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Home", "End", "W", "H", "?"]);

// -- locators -------------------------------------------------------------------------

function parseLoc(s) {
  if (typeof s === "object") return s;
  const m = /^doc:([^@#]+)(?:@([^#]+))?(?:#(.*))?$/.exec(s);
  if (!m) throw new Error("not a locator: " + s);
  const loc = { doc: m[1] };
  if (m[2]) loc.layer = m[2];
  if (m[3]) {
    const sel = {};
    for (const part of m[3].split("&")) {
      const [k, v] = part.split("=");
      if (k === "char") sel.char = v.split(",").map(Number);
      else if (k === "page") sel.page = v.includes("-") ? v.split("-").map(Number) : Number(v);
      else if (k === "xywh") sel.xywh = v.split(",").map(Number);
      else if (k === "sheet") sel.sheet = decodeURIComponent(v);
      else if (k === "bytes") sel.bytes = v.split(",").map(Number);
      else sel[k] = v;
    }
    loc.select = sel;
  }
  return loc;
}
function locString(loc) {
  let s = "doc:" + loc.doc;
  if (loc.layer) s += "@" + loc.layer;
  const sel = loc.select || {};
  const parts = [];
  if (sel.page !== undefined) parts.push("page=" + (Array.isArray(sel.page) ? sel.page.join("-") : sel.page));
  if (sel.char) parts.push("char=" + sel.char.join(","));
  if (sel.xywh) parts.push("xywh=" + sel.xywh.join(","));
  if (sel.sheet !== undefined) parts.push("sheet=" + encodeURIComponent(sel.sheet));
  if (sel.cells) parts.push("cells=" + sel.cells);
  if (sel.bytes) parts.push("bytes=" + sel.bytes.join(","));
  if (parts.length) s += "#" + parts.join("&");
  return s;
}
const short = (h) => (h || "").replace("sha256:", "").slice(0, 10);

// -- data from the viewer -------------------------------------------------------------

const cache = { docs: {}, text: {}, geometry: {}, segments: {}, detected: {}, dates: {}, folded: {} };
async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r.json();
}
// A limited copy's originals: the viewer says when a fetch ends (adhoc.fetched, from its fetching
// thread through the window's event loop). whenFetched(content) resolves then, with "here" or
// "failed", or after `ms` regardless, so a pane checks again even if a word went astray.
const FETCH_CHECK_MS = 15000;
const fetchWaiters = new Map();      // content -> Set of resolve functions
function whenFetched(content, ms) {
  let done, timer;
  const p = new Promise((res) => {
    done = (state) => { clearTimeout(timer); fetchWaiters.get(content)?.delete(done); res(state); };
    timer = setTimeout(() => done("unheard"), ms);
    if (!fetchWaiters.has(content)) fetchWaiters.set(content, new Set());
    fetchWaiters.get(content).add(done);
  });
  p.cancel = () => done("cancelled");
  return p;
}
// a limited copy: start fetching the originals of what's likely to be opened next (no waiting)
function prefetch(locs) {
  const docs = [...new Set(locs.map((l) => parseLoc(l).doc).filter(Boolean))];
  if (docs.length) fetch("/api/prefetch?docs=" + docs.map(encodeURIComponent).join(",")).catch(() => {});
}
async function docInfo(doc) { return cache.docs[doc] ??= getJSON("/api/doc/" + encodeURIComponent(doc)); }
async function layerText(id) {
  return cache.text[id] ??= fetch(`/api/layer/${id}/text`).then((r) => r.text()).then((t) => ({ text: t, cps: Array.from(t) }));
}
async function geometry(id) { return cache.geometry[id] ??= getJSON(`/api/layer/${id}/geometry`); }
async function segments(id) { return cache.segments[id] ??= getJSON(`/api/layer/${id}/segments`); }
// a chunk of an original's bytes, for hex mode (the original never changes, so chunks are kept)
const HEX_CHUNK = 4096;
cache.bytes = {};
async function byteChunk(doc, i) {
  const key = doc + ":" + i;
  return cache.bytes[key] ??= getJSON(`/api/bytes/${encodeURIComponent(doc)}?start=${i * HEX_CHUNK}&end=${(i + 1) * HEX_CHUNK}`)
    .then((r) => { const b = new Uint8Array(r.hex.length / 2); for (let j = 0; j < b.length; j++) b[j] = parseInt(r.hex.substr(2 * j, 2), 16); return b; })
    .catch((e) => { delete cache.bytes[key]; throw e; });
}
// the entities index's detections for a layer (they appear once the index reaches it, so an empty answer isn't kept)
async function detected(id) {
  const d = await (cache.detected[id] ??= getJSON(`/api/layer/${id}/detected`).catch(() => []));
  if (!d.length) delete cache.detected[id];
  return d;
}
// the dates index's date mentions for a layer, the same way
async function layerDates(id) {
  const d = await (cache.dates[id] ??= getJSON(`/api/layer/${id}/dates`).catch(() => []));
  if (!d.length) delete cache.dates[id];
  return d;
}

// -- state -------------------------------------------------------------------------------

const adhoc = {
  panes: [], focused: null, user: "user", history: [], nextId: 1, window: "w1",
  elsewhereMap: {},       // pane ID -> {window, kind}, for every window's panes
  annotations: { definitions: [], tags: [], notes: [], entities: [], links: [], facets: [], filed: [] }, annLogSize: -1,
  // the issue the user is working on (a facet): what isn't filed under it is dimmed; null for all
  facet: (() => { try { return localStorage.getItem("adhoc.facet") || null; } catch { return null; } })(),
  // the entity layer: "all" (known and suggested), "known", or "off"; candidates: detected key -> {docs, …}
  entityMode: (() => { try { return localStorage.getItem("adhoc.entityMode") || "all"; } catch { return "all"; } })(),
  candidates: {}, candidatesAt: 0,
};
window.adhoc = adhoc;

function post(msg) { window.ipc.postMessage(JSON.stringify(msg)); }
function pane(id) { return adhoc.panes.find((p) => p.id === id); }
// Pane IDs are unique across windows: p1, p2, … in the first, w2-p1, … in others.
function newPaneId() { return (adhoc.window === "w1" ? "p" : adhoc.window + "-p") + adhoc.nextId++; }
// A pane in this window or another one.
function paneExists(id) { return !!id && (!!pane(id) || !!adhoc.elsewhereMap[id]); }
function paneKind(id) { return pane(id)?.kind ?? adhoc.elsewhereMap[id]?.kind; }
// Call a method on a pane here or, through the host, in the window that has it.
const RELAYABLE = new Set(["seqOpen", "open", "step", "follow"]);
function callPane(id, method, ...args) {
  const p = pane(id);
  if (p) return p[method]?.(...args);
  if (adhoc.elsewhereMap[id]) post({ type: "relay", pane: id, method, args });
}
function focusedPane() { return pane(adhoc.focused); }
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), 3500);
}
// -- menus -----------------------------------------------------------------------------------
// One menu at a time, under the button that opened it. Items: {label, hint,
// checked, disabled, onclick}, {heading}, or "-" for a separator.

function showMenu(anchor, items, align = "right") {
  const m = $("#menu");
  if (!m.hidden && m.anchor === anchor) return hideMenu();
  hideMenu();
  m.replaceChildren(...items.map((it) => {
    if (it === "-") return el("div", { class: "msep" });
    if (it.heading) return el("div", { class: "mh" }, it.heading);
    return el("button", { role: "menuitem", title: it.title, disabled: it.disabled ? "" : null,
                          onclick: () => { hideMenu(); it.onclick?.(); } },
      ...(items.some((x) => x.checked !== undefined) ? [el("span", { class: "ck" }, it.checked ? "✓" : "")] : []),
      el("span", {}, it.label), it.hint ? el("span", { class: "mhint" }, it.hint) : "");
  }));
  m.hidden = false; m.anchor = anchor;
  anchor.classList.add("open");
  const r = anchor.getBoundingClientRect(), w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(6, Math.min(innerWidth - w - 6, align === "left" ? r.left : r.right - w)) + "px";
  m.style.top = (r.bottom + 4 + h > innerHeight ? Math.max(6, r.top - h - 4) : r.bottom + 4) + "px";
  m.querySelector("button:not(:disabled)")?.focus();
}
// a stand-in anchor for showMenu at a point on the screen (a right-click)
const pointAnchor = (x, y) => ({ getBoundingClientRect: () => new DOMRect(x, y, 0, 0), classList: { add() {}, remove() {} } });
function hideMenu() {
  const m = $("#menu");
  if (m.hidden) return;
  m.hidden = true; m.anchor?.classList.remove("open"); m.anchor = null;
}
document.addEventListener("mousedown", (ev) => { if (!ev.target.closest("#menu, .icon-btn.open")) hideMenu(); }, true);
window.addEventListener("blur", () => hideMenu());
// keys while a menu is open: arrows move, Escape closes (Enter and Space press the button)
function menuKey(ev) {
  const bs = [...$("#menu").querySelectorAll("button:not(:disabled)")];
  const i = bs.indexOf(document.activeElement);
  if (ev.key === "Escape") hideMenu();
  else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") bs[(i + (ev.key === "ArrowDown" ? 1 : -1) + bs.length) % bs.length]?.focus();
  else return;
  ev.preventDefault();
}

// -- light and dark ----------------------------------------------------------------------------
// The interface and documents each have a theme. The interface follows the
// system unless told otherwise; documents follow the interface unless told
// otherwise. Dark documents: page images come inverted from MuPDF (?dark=1),
// presentations and text get dark colors (shell.css), so nothing is filtered
// on screen except a presentation with colors of its own.

const prefGet = (k, d) => { try { return localStorage.getItem(k) || d; } catch { return d; } };
const prefSet = (k, v) => { try { localStorage.setItem(k, v); } catch {} };
// A timeline pane (timeline.py) in the layout the user last chose: vertical unless they chose horizontal (#128)
function timelineOrient(d) {
  const o = prefGet("adhoc.timelineOrient", "v") === "h" ? "h" : "v";
  for (const tl of d?.querySelectorAll?.(".adhoc-tl[data-orient]") || []) tl.dataset.orient = o;
  for (const b of d?.querySelectorAll?.("[data-tl-orient]") || []) b.classList.toggle("on", b.dataset.tlOrient === o);
}
adhoc.theme = { ui: prefGet("adhoc.theme.ui", "system"), doc: prefGet("adhoc.theme.doc", "ui") };
const systemDark = matchMedia("(prefers-color-scheme: dark)");
function uiDark() { return adhoc.theme.ui === "dark" || (adhoc.theme.ui === "system" && systemDark.matches); }
function docDark() { return adhoc.theme.doc === "ui" ? uiDark() : adhoc.theme.doc === "dark"; }
function themeFrame(f) {
  const r = f.contentDocument?.documentElement;
  if (!r) return;
  r.dataset.theme = uiDark() ? "dark" : "light";
  r.dataset.doc = docDark() ? "dark" : "light";
}
function applyTheme() {
  const r = document.documentElement, wasDoc = r.dataset.doc;
  r.dataset.theme = uiDark() ? "dark" : "light";
  r.dataset.doc = docDark() ? "dark" : "light";
  for (const f of document.querySelectorAll("iframe")) themeFrame(f);
  if (wasDoc && wasDoc !== r.dataset.doc) for (const p of adhoc.panes) p.docThemeChanged?.();
  window.adhocTerm?.retheme();
}
// cropping pages' blank margins: one setting for every paginated document
function cropMargins() { return prefGet("adhoc.cropMargins", "") === "1"; }
function setCropMargins(on) {
  prefSet("adhoc.cropMargins", on ? "1" : "");
  for (const p of adhoc.panes) if (p.mode === "page" && p.info) p.relayout();
}
function setTheme(which, v) { adhoc.theme[which] = v; prefSet("adhoc.theme." + which, v); applyTheme(); }
systemDark.addEventListener?.("change", () => applyTheme());
applyTheme();
$("#theme-btn").addEventListener("click", (ev) => showMenu(ev.currentTarget, [
  { heading: "Interface" },
  ...[["system", "Match the system"], ["light", "Light"], ["dark", "Dark"]].map(([v, label]) =>
    ({ label, checked: adhoc.theme.ui === v, onclick: () => setTheme("ui", v) })),
  "-", { heading: "Documents" },
  ...[["ui", "Match the interface"], ["light", "Light"], ["dark", "Dark"]].map(([v, label]) =>
    ({ label, checked: adhoc.theme.doc === v, onclick: () => setTheme("doc", v),
       hint: v === "dark" ? "pages inverted" : "" })),
]));

function addHistory(loc, source) {
  const entry = { at: new Date().toISOString(), loc: typeof loc === "string" ? loc : locString(loc), source };
  adhoc.history.push(entry);                 // this window's, for marking visited items
  if (adhoc.history.length > 1000) adhoc.history.shift();
  post({ type: "history", entry });         // the host keeps every window's, for `view history`
}

// -- "this" (#114) ------------------------------------------------------------------------------
// What the user means by "this": the narrowest thing selected in the focused pane, then what is
// around it, layer by layer outward (the paragraph, the page or document, where it came from,
// the window), like a zipper on the whole window opened at the selection. `view this` gives it
// to Claude, and the host adds what only it can work out: where selected text is in a page's
// source, so "edit this" needs no searching (src/adhocdocs/this.py). Each pane says its own
// layers (thisLayers); the window is the last.
const clip = (s, n) => { s = String(s ?? ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; };
const paneName = (p) => (p.title?.() || $(".pane-title", p.head)?.textContent || p.kind);
function thisOf() {
  const p = focusedPane();
  const layers = p ? (p.thisLayers?.() || [{ what: p.kind, pane: p.id, title: paneName(p) }]) : [];
  // something picked that isn't a pane's own selection: a suggestion, a card in the chat (pickThis)
  const picked = adhoc.picked ? [adhoc.picked.layer] : [];
  const all = [...picked, ...layers, windowLayer(p)];
  return { pane: p?.id ?? null, this: all[0], around: all.slice(1) };
}
function windowLayer(p) {
  return { what: "window", window: adhoc.window, ...(adhoc.facet ? { facet: adhoc.facet } : {}),
    others: adhoc.panes.filter((q) => q !== p).map((q) => ({ pane: q.id, kind: q.kind, title: paneName(q),
      ...(q.source ? { source: q.source } : {}), ...(q.link && q.link === p?.id ? { previews_into_this: true } : {}) })) };
}
// The nearest heading before a node in its document: which part of a page it is in.
function headingBefore(node) {
  let last = null;
  for (const h of node.ownerDocument.querySelectorAll("h1, h2, h3, h4")) {
    if (h === node || h.contains(node)) break;
    if (h.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) last = h; else break;
  }
  return last ? last.textContent.trim() : null;
}
// The status line names "this" when something is selected, so asking Claude about it is the
// obvious next step, without copying anything.
function statusSoon() { clearTimeout(adhoc.statusTimer); adhoc.statusTimer = setTimeout(renderStatus, 60); }
function renderStatus() {
  const bar = $("#status");
  if (!bar) return;
  let t = null;
  try { t = thisOf().this; } catch { t = null; }
  const label = t && thisLabel(t);
  // a passage selected in a document: an agent can check it against the rest of the matter
  const p = focusedPane(), check = t?.what === "selection" && t.text && p?.kind === "document" && p.selection?.select?.char;
  bar.replaceChildren(...(label ? [el("span", {}, "This: "), el("b", {}, label), el("span", { class: "hint" }, t.what === "recipe" ? " · ask your agent for “this one”" : t.what === "suggestion" ? " · ask your agent for “this”" : " · ask your agent about “this”"),
    ...(check ? [el("span", { class: "hint" }, " · or "), el("a", { class: "status-act", title: "An agent searches the matter for what contradicts it, confirms it, or adds to it (a minute or so)",
      onmousedown: (ev) => ev.preventDefault(), onclick: () => startCheck(p, t.text) }, "does anything say otherwise?")] : [])] : []));
}
function thisLabel(t) {
  const ent = t.entity?.known?.[0]?.name || t.entity?.suggested?.name;
  switch (t.what) {
    case "text": return `“${clip(t.text.replace(/\s+/g, " "), 70)}”`;
    case "quotation": return `the quotation “${clip(t.text.replace(/\s+/g, " "), 60)}”`;
    case "selection": return ent || (t.date ? t.date.text || t.date.date || "the date" : t.text ? `“${clip(t.text.replace(/\s+/g, " "), 70)}”` : "the selection");
    case "marks": return plural(t.marks.length, "marked place");
    case "rows": return plural(t.of || t.rows.length, "selected row");
    case "row": return `row ${t.position}: ${clip(t.text, 60)}`;
    case "room": return `${t.title || t.room}${t.kind && t.kind !== "lobby" ? ` (${t.kind})` : ""}, on the map`;
    case "cell": return `the “…” of ${t.room}`;
    case "date": return `${t.date}, on the map`;
    case "suggestion": return `“${clip(t.ask, 90)}”`;
    case "production": return `the production ${t.name}`;
    case "exhibits": return `the exhibit list ${t.name}`;
    case "file": return `the file ${t.name}`;
    case "recipe": return `the kind of report “${t.title}”`;
    default: return null;
  }
}
document.addEventListener("selectionchange", statusSoon);
document.addEventListener("mouseup", statusSoon, true);
document.addEventListener("keyup", statusSoon, true);

function snapshot() {
  return {
    running: true, focused: adhoc.focused, facet: adhoc.facet,
    windows: [{ id: adhoc.window, layout: adhoc.tile || "tabs", tree: treeSpec(),
                panes: [...leaves(), ...(adhoc.side ? [adhoc.side] : [])], ...(adhoc.side ? { above_chat: adhoc.side } : {}) }],
    panes: adhoc.panes.map((p) => p.state()),
  };
}

// -- layout ---------------------------------------------------------------------------------
// A window's panes are arranged in a tree. Its root is a row of tabs; a tab
// holds a pane or a split, and a split puts a view beside the views it led to
// (a page and the documents its references opened), which are themselves
// tabs. Unrelated views get tabs of their own, so columns are spent only on
// views that are read together:
//
//   tabs(split(page, tabs(doc, doc)), split(page, tabs(doc)), list)
//
// Panes are never moved in the DOM (an iframe moved there reloads): they stay
// in #panes, positioned over the slots the tree is drawn with.

const tabsNode = (children = [], active = 0) => ({ type: "tabs", children, active });
const splitNode = (children, dir = "v") => ({ type: "split", dir, children, sizes: children.map(() => 1) });
const leafNode = (id) => ({ type: "pane", id });
adhoc.tree = tabsNode();
adhoc.tile = null;          // null: the root's tabs one at a time; or "split-v", "split-h", "grid" to tile them
adhoc.focusStack = [];      // most recently focused last, for where focus goes when a pane closes
adhoc.portrait = false;     // the panes' area is tall and narrow: side-by-side splits are drawn one above the other
adhoc.side = null;          // the pane above the chat (#130), out of the tree; only while the chat is in this window

// -- above the chat (#130) ------------------------------------------------------------------
// When the chat (or Claude Code's terminal) is docked in the window, the column it is in
// can hold one pane above it: a timeline or a map beside the conversation, while the
// documents keep the rest of the window. Like every pane, it stays in #panes, drawn over
// #side-cell. Without a dock it goes back among the tabs.
const hasDock = () => document.body.classList.contains("has-dock") && !$("#dock").hidden;
const canSide = (id) => hasDock() && !!pane(id) && pane(id).kind !== "home";
function toSide(id) {
  if (!canSide(id) || adhoc.side === id) return;
  const was = adhoc.side;
  removeLeaf(id);
  adhoc.side = id;
  if (was && pane(was)) placeTop(was);          // one pane there: the one it replaces goes back to the tabs
  focus(id);
}
function fromSide(focusIt = true) {
  const id = adhoc.side;
  if (!id) return;
  adhoc.side = null;
  if (pane(id)) placeTop(id);
  if (focusIt && pane(id)) focus(id); else renderTabs();
}
// the chat went away (or moved to a window of its own): the pane above it comes back
function sideCheck() {
  if (adhoc.side && (!hasDock() || !pane(adhoc.side))) { const id = adhoc.side; adhoc.side = null; if (pane(id)) placeTop(id); return true; }
  return false;
}
function drawSide() {
  const on = !!adhoc.side && hasDock();
  $("#side-slot").hidden = !on; $("#side-split").hidden = !on;
  if (!on) return;
  const p = pane(adhoc.side);
  $("#side-bar").replaceChildren(
    el("span", { class: "side-label" }, "Above the chat"),
    el("button", { class: "icon-btn", "aria-label": "Back with the documents", title: "Back with the documents",
                   onclick: () => fromSide() }, "⇥"),
    el("button", { class: "icon-btn", "aria-label": "Close " + (p?.title() || ""), title: "Close",
                   onclick: () => closePane(adhoc.side) }, "×"));
  try { const h = localStorage.getItem("adhoc.sideHeight"); if (h) $("#side-slot").style.flexBasis = h; } catch {}
}
// dragging the line between the pane above and the chat
document.addEventListener("mousedown", (ev) => {
  if (ev.target.id !== "side-split") return;
  ev.preventDefault();
  const slot = $("#side-slot"), dock = $("#dock");
  const startY = ev.clientY, startH = slot.getBoundingClientRect().height, max = dock.getBoundingClientRect().height - 160;
  document.body.classList.add("dragging", "drag-h");
  const move = (e) => { slot.style.flexBasis = Math.max(120, Math.min(max, startH + e.clientY - startY)) + "px"; positionPanes(); };
  const up = () => {
    document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up);
    document.body.classList.remove("dragging", "drag-h");
    try { localStorage.setItem("adhoc.sideHeight", slot.style.flexBasis); } catch {}
    positionPanes();
  };
  document.addEventListener("mousemove", move); document.addEventListener("mouseup", up);
});
new ResizeObserver(() => positionPanes()).observe($("#side-cell"));
// the menu a tab's right-click shows: for now, where the pane goes
function tabMenu(ev, node) {
  if (node.type !== "pane" || !canSide(node.id)) return;
  ev.preventDefault();
  showMenu(pointAnchor(ev.clientX, ev.clientY), [
    { label: "Put above the chat", title: "Beside the conversation, while the documents keep the rest of the window",
      onclick: () => toSide(node.id) }], "left");
}

// A split as drawn: side by side ("v") becomes stacked ("h") in a portrait area.
const splitDir = (node) => (adhoc.portrait && node.dir === "v" ? "h" : node.dir);
// Portrait from 1.2 times taller than wide, back to landscape only once wider than tall,
// so a window near square doesn't flip back and forth as it is resized.
function checkPortrait() {
  const r = $("#panes").getBoundingClientRect();
  if (!r.width || !r.height) return false;
  const was = adhoc.portrait;
  adhoc.portrait = was ? r.height >= r.width : r.height > 1.2 * r.width;
  return was !== adhoc.portrait;
}

// The nodes from the root down to a pane's leaf, or null.
function pathTo(id, node = adhoc.tree, path = []) {
  if (node.type === "pane") return node.id === id ? [...path, node] : null;
  for (const c of node.children) { const r = pathTo(id, c, [...path, node]); if (r) return r; }
  return null;
}
function leaves(node = adhoc.tree) { return node.type === "pane" ? [node.id] : node.children.flatMap((c) => leaves(c)); }
function addTab(group, node) { group.children.push(node); group.active = group.children.length - 1; }
function replaceChild(parent, old, node) {
  parent.children[parent.children.indexOf(old)] = node;
}

// A new, unrelated view: a tab of its own.
function placeTop(id) { addTab(adhoc.tree, leafNode(id)); }
// A view opened from another (a reference in a page, a list's item): beside it,
// in the group of views it has opened, as a new tab there.
function placeBeside(srcId, id) {
  const path = pathTo(srcId);
  if (!path || path.length < 2) return placeTop(id);
  const leaf = path[path.length - 1], parent = path[path.length - 2];
  if (parent.type === "split") {
    const next = parent.children[parent.children.indexOf(leaf) + 1];
    if (next?.type === "tabs") return addTab(next, leafNode(id));
    if (next) return replaceChild(parent, next, tabsNode([next, leafNode(id)], 1));
  }
  // a view that is itself beside the one that opened it: its neighbors take the
  // new one, so columns don't multiply
  const grand = path[path.length - 3];
  if (parent.type === "tabs" && grand?.type === "split" && grand.children.indexOf(parent) > 0) return addTab(parent, leafNode(id));
  replaceChild(parent, leaf, splitNode([leaf, tabsNode([leafNode(id)])]));
}
// Take a pane's leaf out, folding away groups and splits it leaves empty or alone.
function removeLeaf(id) {
  const path = pathTo(id);
  if (!path) return;
  for (let i = path.length - 1; i > 0; i--) {
    const node = path[i], parent = path[i - 1], k = parent.children.indexOf(node);
    const gone = node.type === "pane" || node.children.length === 0;
    if (gone) {
      parent.children.splice(k, 1);
      if (parent.sizes) parent.sizes.splice(k, 1);
      if (parent.type === "tabs" && (parent.active > k || parent.active === parent.children.length)) parent.active = Math.max(0, parent.active - 1);
      continue;
    }
    if (node.type === "split" && node.children.length === 1) {
      const only = node.children[0];
      // tabs left alone in a tab: its tabs join the outer ones
      if (parent.type === "tabs" && only.type === "tabs") {
        parent.children.splice(k, 1, ...only.children);
        if (parent.active === k) parent.active = k + only.active;
        else if (parent.active > k) parent.active += only.children.length - 1;
      } else parent.children[k] = only;
    }
    break;
  }
}

function tabLabel(node) {
  if (node.type === "pane") {
    const p = pane(node.id);
    if (!p) return node.id;
    return p.kind === "home" ? "⌂ Overview" : `${p.id} · ${p.title()}`;
  }
  const ids = leaves(node);
  const first = pane(ids[0]);
  return (first?.kind === "home" ? "⌂ Overview" : first ? first.title() : ids[0]) + (ids.length > 1 ? `  +${ids.length - 1}` : "");
}
function tabTitle(node) {
  return leaves(node).map((id) => { const p = pane(id); return p ? `${p.id} · ${p.title()}` : id; }).join("\n");
}

function renderTabs() {
  sideCheck();
  const slots = new Map();
  const focusedPath = adhoc.focused ? pathTo(adhoc.focused) || [] : [];
  const strip = (node, into) => {
    node.active = Math.max(0, Math.min(node.active, node.children.length - 1));
    into.replaceChildren(...node.children.map((c, i) => {
      const home = c.type === "pane" && pane(c.id)?.kind === "home";
      const cls = ["lt-tab", i === node.active ? "on" : "", focusedPath.includes(c) ? "focused" : "", home ? "home-tab" : ""].filter(Boolean).join(" ");
      return el("div", { class: cls, role: "tab", title: home ? "Overview: what this matter holds (H)" : tabTitle(c),
                         oncontextmenu: (ev) => tabMenu(ev, c),
                         onclick: () => focus(adhoc.focusStack.findLast((id) => leaves(c).includes(id)) || leaves(c)[0]) },
        el("span", { class: "label" }, tabLabel(c)),
        home ? "" : el("span", { class: "x", title: c.type === "pane" ? "Close" : "Close these panes",
                                 onclick: (ev) => { ev.stopPropagation(); for (const id of leaves(c)) closePane(id); } }, "×"));
    }));
    return into;
  };
  const build = (node, top = false) => {
    if (node.type === "pane") { const s = el("div", { class: "lt-slot" }); slots.set(node.id, s); return s; }
    if (node.type === "split") {
      // stacked for a tall window: what was opened goes on top, above the view it came from
      const box = el("div", { class: "lt-split " + splitDir(node) + (splitDir(node) !== node.dir ? " rev" : "") });
      node.children.forEach((c, i) => {
        if (i) box.append(el("div", { class: "lt-splitter", onmousedown: (ev) => dragSplitter(ev, node, i, box) }));
        const cell = build(c);
        cell.style.flex = `${node.sizes[i] ?? 1} 1 0`;
        box.append(cell);
      });
      return box;
    }
    const tiled = top && (adhoc.portrait && adhoc.tile === "split-v" ? "split-h" : adhoc.tile);
    if (top) strip(node, $("#tabs"));
    const body = el("div", { class: "lt-body" + (tiled ? " " + tiled : "") });
    node.children.forEach((c, i) => { if (tiled || i === node.active) body.append(build(c)); });
    if (top) return body;
    // a group of one shows no tab strip: the pane's own header says what it is
    return el("div", { class: "lt-tabs" }, ...(node.children.length > 1 ? [strip(node, el("div", { class: "lt-strip" }))] : []), body);
  };
  checkPortrait();
  $("#layout").replaceChildren(build(adhoc.tree, true));
  drawSide();
  if (adhoc.side && hasDock()) slots.set(adhoc.side, $("#side-cell"));
  adhoc.slots = slots;
  dockLayout();
  for (const p of adhoc.panes) p.root.classList.toggle("focused", p.id === adhoc.focused);
  // a pane in a split drawn one above another lays itself out in columns, so divisions don't pile up
  const stacked = new Set();
  const walk = (node, inH) => {
    if (node.type === "pane") { if (inH) stacked.add(node.id); return; }
    node.children.forEach((c) => walk(c, inH || (node.type === "split" && splitDir(node) === "h")));
  };
  walk(adhoc.tree, adhoc.portrait && adhoc.tile === "split-v");
  for (const p of adhoc.panes) p.root.classList.toggle("stacked", stacked.has(p.id));
  positionPanes();
}
// A window holding only the terminal shows only the terminal.
function dockLayout() {
  if (sideCheck()) return renderTabs();
  drawSide();
  document.body.classList.toggle("dock-only", !adhoc.panes.length && document.body.classList.contains("has-dock"));
}
// Each pane over its slot; panes in tabs not showing are hidden.
function positionPanes() {
  const origin = $("#panes").getBoundingClientRect();
  for (const p of adhoc.panes) {
    const s = adhoc.slots?.get(p.id);
    if (!s) { p.root.style.display = "none"; continue; }
    const r = s.getBoundingClientRect();
    // whole pixels, so page images inside land on the screen's pixels and stay sharp
    const L = Math.round(r.left - origin.left), T = Math.round(r.top - origin.top);
    Object.assign(p.root.style, { display: "", left: `${L}px`, top: `${T}px`,
                                  width: `${Math.round(r.right - origin.left) - L}px`, height: `${Math.round(r.bottom - origin.top) - T}px` });
  }
}
new ResizeObserver(() => (checkPortrait() ? renderTabs() : positionPanes())).observe($("#panes"));
function dragSplitter(ev, node, i, box) {
  ev.preventDefault();
  const cells = [...box.children].filter((c) => !c.classList.contains("lt-splitter"));
  const a = cells[i - 1], b = cells[i], horiz = splitDir(node) === "v";
  const size = (e) => (horiz ? e.getBoundingClientRect().width : e.getBoundingClientRect().height);
  const pairPx = size(a) + size(b), pairW = node.sizes[i - 1] + node.sizes[i], startA = size(a);
  const sign = box.classList.contains("rev") ? -1 : 1;      // drawn in reverse: the first cell is below
  const start = horiz ? ev.clientX : ev.clientY;
  document.body.classList.add("dragging", horiz ? "drag-v" : "drag-h");
  const move = (e) => {
    const aPx = Math.max(120, Math.min(pairPx - 120, startA + sign * ((horiz ? e.clientX : e.clientY) - start)));
    node.sizes[i - 1] = pairW * aPx / pairPx; node.sizes[i] = pairW - node.sizes[i - 1];
    a.style.flex = `${node.sizes[i - 1]} 1 0`; b.style.flex = `${node.sizes[i]} 1 0`;
    positionPanes();
  };
  const up = () => {
    document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up);
    document.body.classList.remove("dragging", "drag-v", "drag-h");
    changed();
  };
  document.addEventListener("mousemove", move); document.addEventListener("mouseup", up);
}
// The tree for `view state`: a pane ID, {tabs, active} or {split, sizes}.
function treeSpec(node = adhoc.tree) {
  if (node.type === "pane") return node.id;
  if (node.type === "tabs") return { tabs: node.children.map((c) => treeSpec(c)), active: node.active };
  return { split: node.dir, children: node.children.map((c) => treeSpec(c)), sizes: node.sizes.map((s) => Math.round(s / node.sizes.reduce((x, y) => x + y, 0) * 100) / 100) };
}

// Show a pane: every group on the way shows the tab that leads to it.
function reveal(id, render = true) {
  if (id === adhoc.side && pane(id)) { if (render) renderTabs(); return true; }
  const path = pathTo(id);
  if (!path) return false;
  for (let i = 0; i < path.length - 1; i++) if (path[i].type === "tabs") path[i].active = path[i].children.indexOf(path[i + 1]);
  if (render) renderTabs();
  return true;
}
function focus(id) {
  if (!pane(id) || !reveal(id, false)) return;
  dropPicked();
  statusSoon();
  adhoc.focused = id;
  adhoc.focusStack = [...adhoc.focusStack.filter((x) => x !== id), id];
  renderTabs();
  pane(id).refresh?.();
}
// Add a pane: by default as a tab of its own; {beside: id} puts it with the
// views that pane opened.
function addPane(p, focusIt = true, where = {}) {
  adhoc.panes.push(p);
  $("#panes").append(p.root);
  p.root.addEventListener("mousedown", () => focus(p.id), true);
  if (where.beside && pathTo(where.beside)) placeBeside(where.beside, p.id); else placeTop(p.id);
  if (focusIt || !adhoc.focused) focus(p.id); else renderTabs();
  return p;
}
function closePane(id, moving = false) {
  const p = pane(id);
  if (!p) throw new Error("no pane " + id);
  p.root.remove();
  clearInterval(p.timer);
  adhoc.panes = adhoc.panes.filter((x) => x !== p);
  removeLeaf(id);
  if (adhoc.side === id) adhoc.side = null;
  adhoc.focusStack = adhoc.focusStack.filter((x) => x !== id);
  if (!moving) for (const q of adhoc.panes) if (q.link === id) q.link = null;
  if (adhoc.focused === id) {
    adhoc.focused = null;
    const next = adhoc.focusStack[adhoc.focusStack.length - 1] || leaves()[0] || adhoc.side;
    if (next) return focus(next);
  }
  if (adhoc.focused) reveal(adhoc.focused); else renderTabs();
}

// -- selections in any DOM that marks text with offsets -----------------------------------
// Elements with data-s (the viewer's own) or data-o (presentations) carry the
// layer offset of their first character.

function offsetOf(node, off) {
  const e = node.nodeType === 3 ? node.parentElement : node;
  const base = e && e.closest("[data-s],[data-o]");
  if (!base) return null;
  const start = Number(base.dataset.s ?? base.dataset.o);
  const r = base.ownerDocument.createRange();
  r.setStart(base, 0);
  try { r.setEnd(node, off); } catch { return start; }
  return start + cpLen(r.toString());
}
function selectionRange(doc) {
  const sel = doc.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
  const r = sel.getRangeAt(0);
  let s = offsetOf(r.startContainer, r.startOffset), e = offsetOf(r.endContainer, r.endOffset);
  if (s === null || e === null) {
    // an end outside any marked element: use the marked elements inside the range
    const marked = [...doc.querySelectorAll("[data-s],[data-o]")].filter((x) => r.intersectsNode(x));
    if (!marked.length) return null;
    const first = marked[0], last = marked[marked.length - 1];
    if (s === null) s = Number(first.dataset.s ?? first.dataset.o);
    if (e === null) e = Number(last.dataset.s ?? last.dataset.o) + cpLen(last.textContent);
  }
  return s < e ? [s, e] : null;
}
// The marked elements of a DOM, by offset, for pointAt to search.
function markedIndex(root) {
  const marked = [...root.querySelectorAll("[data-s],[data-o]")].map((m) => [Number(m.dataset.s ?? m.dataset.o), m]);
  marked.sort((a, b) => a[0] - b[0]);
  return marked;
}
// The DOM point for a layer offset.
function pointAt(root, off, index = null) {
  let best = null;
  if (index) {
    let lo = 0, hi = index.length - 1;
    while (lo <= hi) { const mid = (lo + hi) >> 1; if (index[mid][0] <= off) { best = index[mid][1]; lo = mid + 1; } else hi = mid - 1; }
  } else {
    for (const m of root.querySelectorAll("[data-s],[data-o]")) {
      const b = Number(m.dataset.s ?? m.dataset.o);
      if (b <= off && (!best || b >= Number(best.dataset.s ?? best.dataset.o))) best = m;
    }
  }
  if (!best) return null;
  let left = off - Number(best.dataset.s ?? best.dataset.o);
  const walker = root.ownerDocument.createTreeWalker(best, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const cps = Array.from(n.data);
    if (left <= cps.length) return [n, cps.slice(0, left).join("").length];
    left -= cps.length;
  }
  return [best, best.childNodes.length];
}
function rangeRects(root, s, e, index = null) {
  const a = pointAt(root, s, index), b = pointAt(root, e, index);
  if (!a || !b) return [];
  const r = root.ownerDocument.createRange();
  r.setStart(...a); r.setEnd(...b);
  return [...r.getClientRects()];
}
function drawRangeBoxes(container, scroller, root, s, e, cls, index = null) {
  const origin = container.getBoundingClientRect();
  // a scrolled body's own box moves with it; a scrolled pane's doesn't
  const [dx, dy] = container.tagName === "BODY" ? [0, 0] : [container.scrollLeft, container.scrollTop];
  for (const rc of rangeRects(root, s, e, index)) {
    container.append(el("div", { class: "hlbox " + cls, style:
      `left:${rc.left - origin.left + dx}px;top:${rc.top - origin.top + dy}px;width:${rc.width}px;height:${rc.height}px` }));
  }
}

// -- downloads ---------------------------------------------------------------------------------

// The modes' names in the header, and what each shows.
const MODES = {
  page: { label: "Pages", title: "The pages as they print" },
  flow: { label: "Formatted", title: "The document as it reads, with its formatting" },
  text: { label: "Extracted text", title: "The extracted text, line by line: exactly what search, quotes and your agent read" },
  grid: { label: "Cells", title: "The sheet's cells, one sheet at a time" },
  hex: { label: "Bytes", title: "The original's bytes, exactly as collected" },
};
// a tag's color, made light enough to highlight with: text under it stays readable
function lighten(hex, k = 0.5) {
  const m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i.exec(hex || "");
  if (!m) return "#ffe066";
  return "#" + [m[1], m[2], m[3]].map((x) => Math.round(parseInt(x, 16) + (255 - parseInt(x, 16)) * k).toString(16).padStart(2, "0")).join("");
}
function fmtSize(n) {
  if (n == null) return "";
  return n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(n < 10240 ? 1 : 0) + " KB" : (n / 1048576).toFixed(1) + " MB";
}
// Wrap the text between two layer offsets in elements from `make`, one per
// text node it crosses; the text itself is unchanged, so later offsets still
// hold. Returns the last wrapper, or null if the range isn't there.
function wrapRange(root, s, e, make) {
  const a = pointAt(root, s), b = pointAt(root, e);
  if (!a || !b) return null;
  const d = root.ownerDocument, r = d.createRange();
  try { r.setStart(...a); r.setEnd(...b); } catch { return null; }
  const top = r.commonAncestorContainer.nodeType === 3 ? r.commonAncestorContainer.parentNode : r.commonAncestorContainer;
  const texts = [], w = d.createTreeWalker(top, NodeFilter.SHOW_TEXT);
  for (let n; (n = w.nextNode());) if (r.intersectsNode(n)) texts.push(n);
  let last = null;
  for (const t of texts) {
    const from = t === r.startContainer ? r.startOffset : 0, to = t === r.endContainer ? r.endOffset : t.data.length;
    if (to <= from) continue;
    const mid = from > 0 ? t.splitText(from) : t;
    if (to - from < mid.data.length) mid.splitText(to - from);
    const m = make();
    mid.replaceWith(m); m.append(mid);
    last = m;
  }
  return last;
}
// How MuPDF lays out a document for a PDF: print styles, not the screen's.
// Helvetica and Courier are MuPDF's own, so the PDF carries a small font, not a system one.
const PRINT_CSS = `
@page { margin: 54pt 60pt; }
body { font-family: Helvetica, sans-serif; font-size: 10.5pt; line-height: 1.4; color: #111; margin: 0; }
header.doc-head { border-bottom: 1pt solid #999; padding-bottom: 4pt; margin-bottom: 10pt; }
header.doc-head .t { font-weight: bold; font-size: 13pt; }
header.doc-head .m { color: #666; font-size: 9pt; }
.adhoc-flow p { margin: 0 0 2pt; }
.adhoc-flow p.header { font-weight: bold; }
.adhoc-flow p.chat-note, .adhoc-flow p.attachment { font-size: 9pt; color: #555; }
.adhoc-flow p.quoted { color: #555; border-left: 2pt solid #ccc; padding-left: 6pt; }
.adhoc-flow p.footnote, .adhoc-flow p.endnote, .adhoc-flow p.comment, .adhoc-flow p.header-footer { font-size: 9pt; color: #444; }
.adhoc-flow.plain p { font-family: Courier, monospace; font-size: 9pt; white-space: pre-wrap; margin: 0; }
.adhoc-flow .pagebreak { border-top: 1pt dashed #bbb; margin: 6pt 0; }
.adhoc-flow img { max-width: 100%; }
.adhoc-inline-image.missing, .adhoc-remote { color: #8a5a00; font-size: 9pt; }
sup.nref { color: #1a4fb0; font-size: 7.5pt; font-weight: bold; }
section.notes { margin-top: 18pt; border-top: 1pt solid #999; padding-top: 6pt; font-size: 9.5pt; }
section.notes h2 { font-size: 11pt; margin: 0 0 6pt; }
section.notes .by { color: #666; }
`;
const exportWaiting = new Map();
let exportSeq = 0;
function exportRequest(request) {
  const id = ++exportSeq;
  return new Promise((res) => { exportWaiting.set(id, res); post({ type: "export", id, request }); });
}
adhoc.exported = (id, result) => { const res = exportWaiting.get(id); exportWaiting.delete(id); res?.(downloaded(result)); };
// In a browser (web.js), a download comes with its bytes, to hand to the browser: {saved: its name, downloaded: true}.
function downloaded(r) {
  if (!r?.download) return r;
  const { name, data } = r.download;
  const bin = atob(data), bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const url = URL.createObjectURL(new Blob([bytes]));
  const a = el("a", { href: url, download: name, hidden: "" });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
  return { saved: name, downloaded: true };
}
const savedTo = (r) => (r.downloaded ? "Downloaded " : "Saved to ") + r.saved;

// -- document panes ---------------------------------------------------------------------------

class DocumentPane {
  constructor(id) {
    this.id = id; this.kind = "document"; this.info = null; this.layer = null; this.mode = null;
    this.selection = null; this.marks = []; this.highlights = []; this.sequence = null; this.visible = null; this.region = null;
    this.hlCur = null;                        // the highlight the user stepped to, if any
    this.root = el("section", { class: "pane docpane", "data-pane": id });
    this.head = el("div", { class: "pane-head" });
    this.links = el("div", { class: "pane-links" });
    this.strip = el("div", { class: "pane-dates" });
    this.nav = el("div", { class: "pane-nav", hidden: "" });
    this.body = el("div", { class: "pane-body", tabindex: "0" });
    this.side = el("div", { class: "pane-side" });
    // the stepping bar goes first: everything under it (head, dates, links) changes height from one
    // document to the next, and the Prev/Next buttons must stay put while clicking through.
    // The title bar shows only when the pane is stacked (one above another in a tall window): the
    // head's controls, the dates, links and sequence then move to the right-hand column, and it
    // keeps the name on top.
    this.titlebar = el("div", { class: "pane-titlebar" });
    this.root.append(this.titlebar, this.nav, this.head, this.strip, this.links, el("div", { class: "pane-split" }, this.body, this.side));
    this.body.addEventListener("scroll", () => this.onScroll());
    this.watchHover(document, this.body);
    // pages are laid out to the pane's width: lay them out again when it changes
    let lastWidth = 0;
    new ResizeObserver(() => {
      const w = this.body.clientWidth;
      // text and flow modes reflow on their own: only the marks drawn over them move
      if (this.mode !== "page" && this.info) { clearTimeout(this.redrawTimer); this.redrawTimer = setTimeout(() => this.drawBoxes(), 120); return; }
      if (this.mode !== "page" || !this.info || Math.abs(w - lastWidth) < 20) return;
      lastWidth = w;
      clearTimeout(this.resizeTimer);
      this.resizeTimer = setTimeout(() => this.relayout(), 150);
    }).observe(this.body);
  }
  async relayout() {
    this.updateStatus();                      // where it is now, even if the scroll hasn't been reported yet
    const top = this.visible?.page?.[0];
    await this.render();
    // just opened beside something, the pane is laid out again while it opens: keep to the place it was opened at
    if (this.aim && performance.now() < this.aimUntil) await this.scrollTo(this.aim);
    else if (top && this.pageEls?.[top - 1]) this.body.scrollTop = this.pageTop(this.pageEls[top - 1]) - 8;
  }
  // a chat day is known by its conversation and day ("#shipping, 2024-01-15"), not its file name
  title() { return this.info ? ((this.info.meta.kind === "chat" && this.info.meta.title) || this.info.meta.name || short(this.info.doc)) : "(empty)"; }
  // the modes this document and layer can be shown in, the default first
  modes() {
    const info = this.info, layer = this.currentLayer();
    if (!info) return [];
    // hex shows the original's bytes: for any document, and the only mode for one nothing reads
    return [info.meta.kind === "spreadsheet" && layer && "grid", info.pages && "page", layer?.presentation && "flow",
            (layer || info.size == null) && "text", info.size != null && "hex"].filter(Boolean);
  }
  // the modes offered in the header: hex (the original's bytes) is in the ⋯ menu,
  // unless it's the only one or showing now
  shownModes() { return this.modes().filter((m) => m !== "hex" || this.mode === "hex" || this.modes().length === 1); }
  currentLayer() { return this.info?.layers.find((l) => l.id === this.layer); }
  state() {
    return {
      id: this.id, kind: "document", mode: this.mode, doc: this.info?.doc, layer: this.layer, view: this.currentLayer()?.view,
      visible: this.visible, sequence: this.sequence && { position: this.sequence.position + 1, length: this.sequence.items.length, from: this.sequence.from },
      selection: this.selection, marks: this.marks,
      highlights: this.highlights.map((h) => ({ loc: h.loc, label: h.label, ...(h.asked ? { asked: true } : {}), ...(h === this.hlCur ? { current: true } : {}) })),
      ...(this.selectionEntity() ? { entity: this.selectionEntity() } : {}),
      ...(this.selectionDate() ? { date: this.selectionDate() } : {}),
      dated: this.info?.dated?.date ? { date: this.info.dated.date, source: this.info.dated.source } : null,
      entities: this.ents ? { known: this.ents.known.length, suggested: this.ents.suggested.length, display: adhoc.entityMode } : null,
      // what the user asked an agent about this document (#135), its answers being the highlights marked asked
      ...(this.asked ? { asked: { query: this.asked.query, state: this.asked.state, passages: this.highlights.filter((h) => h.asked).length } } : {}),
      ...(this.outline() ? { outline: this.outline().entries.length } : {}),
      open_ms: this.timings || [],
    };
  }

  // "this" (#114): the selection (or the marks), then the document, then the pane it was opened from
  thisLayers() {
    const meta = this.info?.meta || {};
    const doc = { what: "document", pane: this.id, doc: this.info?.doc ?? null, name: meta.name ?? null, kind: meta.kind ?? null,
      ...(meta.custodian ? { custodian: meta.custodian } : {}), ...(this.info?.dated?.date ? { date: this.info.dated.date } : {}),
      mode: this.mode, ...(this.sequence ? { sequence: { position: this.sequence.position + 1, length: this.sequence.items.length } } : {}) };
    const from = adhoc.panes.find((q) => q.link === this.id);
    const came = from ? [{ what: "opened from", pane: from.id, kind: from.kind, title: paneName(from), ...(from.source ? { file: from.source } : {}),
      ...(from.cursor >= 0 ? { row: from.cursor + 1 } : {}) }] : [];
    // opened by clicking a quotation in a page: that quotation is "this", the document around it
    const q = adhoc.lastQuote, d = this.info?.doc, page = q && pane(q.pane);
    if (!this.selection && page && d && q.loc.includes(d.slice(7, 19))) {
      return [{ what: "quotation", ref: q.ref, loc: q.loc, text: q.text, ...(page.source ? { source: page.source } : {}) }, doc,
              { what: "quoted in", pane: page.id, kind: page.kind, title: paneName(page), ...(page.source ? { file: page.source } : {}) }];
    }
    if (this.selection) {
      const s = this.root.ownerDocument.getSelection();
      const text = s && !s.isCollapsed && this.root.contains(s.anchorNode) ? s.toString() : "";
      const entity = this.selectionEntity(), date = this.selectionDate();
      return [{ what: "selection", loc: this.selection, ...(text ? { text: clip(text, 600) } : {}), ...(entity ? { entity } : {}), ...(date ? { date } : {}) }, doc, ...came];
    }
    if (this.marks?.length) return [{ what: "marks", marks: this.marks }, doc, ...came];
    return [doc, ...came];
  }

  async open(locIn, opts = {}) {
    this.openedAt = performance.now();        // for open_ms: until the first page (or text) is showing
    this.firstPage = new Promise((r) => { this.firstPageShown = r; });
    const loc = parseLoc(locIn);
    const info = await docInfo(loc.doc);
    const fresh = !this.info || this.info.doc !== info.doc;
    if (fresh) { this.fetchToken = null; this.fetchNote = null; }
    this.info = info;
    let layer = loc.layer && info.layers.find((l) => l.id === loc.layer);
    if (opts.view) layer = info.layers.find((l) => l.view === opts.view) || layer;
    if (!layer && !fresh) layer = this.currentLayer();
    this.layer = (layer || info.layers.find((l) => l.primary) || info.layers[0] || {}).id || null;
    const paged = !!info.pages && this.currentLayer()?.geometry !== false;
    const sel = loc.select || {};
    this.aim = loc.select ? loc : null;
    this.aimUntil = Infinity;
    const mode = opts.mode || (sel.bytes && "hex") || (fresh ? null : this.mode) || this.modes()[0];
    this.mode = this.modes().includes(mode) ? mode : (this.modes()[0] || "text");
    if (fresh) { this.grid = null; this.hex = null; }
    if (fresh) { this.selection = null; this.highlights = []; this.hlCur = null; }
    await this.render();
    if (sel.char || sel.cells || sel.bytes || sel.page !== undefined) {
      this.flash(loc);
      await this.scrollTo(loc);
    }
    this.aimUntil = performance.now() + 2000;
    if (!opts.quiet) addHistory(loc, opts.source || "user");
    renderTabs();
    // a limited copy without this original: the text shows now, and the original once it's fetched
    if (info.fetchable && !this.fetchToken) this.awaitOriginal(info.doc, locIn);
  }

  // Ask the viewer to fetch this document's original (it answers at once), then wait for it to say
  // the fetch ended (adhoc.fetched): then show it, unless the user has started working in the text
  // meanwhile, when a link offers it. Opening another document ends the wait.
  async awaitOriginal(doc, loc, retry = false) {
    const token = (this.fetchToken = {});
    const mine = () => this.fetchToken === token && this.info?.doc === doc;
    const content = this.info.content;
    this.setFetchNote({ text: "Fetching the original… its text is here meanwhile" });
    for (;;) {
      const ended = whenFetched(content, FETCH_CHECK_MS);       // listening before asking: it can't be missed
      const r = await getJSON("/api/fetch/" + encodeURIComponent(doc) + (retry ? "?retry=1" : "")).catch(() => ({ state: "failed" }));
      retry = false;
      if (!mine()) return ended.cancel();
      if (r.state !== "fetching") ended.cancel();
      if (r.state === "here") {
        delete cache.docs[doc];
        const show = async () => {
          if (this.info?.doc !== doc) return;
          this.fetchToken = null; this.fetchNote = null; this.info = null;     // as if opened afresh: pages, hex
          await this.open(loc, { quiet: true, source: "fetch" });
        };
        if (this.selection || (this.highlights || []).length) {
          this.fetchToken = null;
          return this.setFetchNote({ text: "The original is here:", action: ["show it", show] });
        }
        return show();
      }
      if (r.state !== "fetching") {
        this.fetchToken = null;
        return this.setFetchNote(r.state === "failed"
          ? { text: "The original couldn't be fetched (is the hub reachable?). Its text is here.", failed: true,
              action: ["try again", () => { this.fetchToken = null; this.awaitOriginal(doc, loc, true); }] }
          : null);
      }
      await ended;              // told it ended (or, if that was somehow missed, a while passed): ask again
      if (!mine()) return;
    }
  }
  setFetchNote(note) {
    this.fetchNote = note;
    const span = $(".fetchnote", this.head);
    if (!span) return;
    span.hidden = !note;
    span.classList.toggle("failed", !!note?.failed);
    span.replaceChildren(...(note ? [note.text, ...(note.action ? [" ", el("a", { onclick: note.action[1] }, note.action[0])] : [])] : []));
  }

  async render() {
    const info = this.info, layer = this.currentLayer();
    const modes = this.shownModes();
    this.head.replaceChildren(
      info.meta.kind ? el("span", { class: "pane-kind", title: info.meta.content_type || info.meta.kind }, info.meta.kind) : "",
      el("span", { class: "pane-title", title: info.doc }, this.title()),
      // a received document: its Bates range and who produced it
      info.meta.produced ? el("span", { class: "produced", title: `Produced to us by ${info.meta.produced.party}, volume ${info.meta.produced.volume}` +
          (info.meta.produced.control !== info.meta.produced.begin ? `; control number ${info.meta.produced.control}` : "") +
          (info.meta.produced.as === "native" ? "; produced natively" : "") },
        (info.meta.produced.begin === info.meta.produced.end ? info.meta.produced.begin : `${info.meta.produced.begin}–${info.meta.produced.end}`) +
        " · " + info.meta.produced.party) : "",
      // layers: only when there's a choice (the primary one, the one search reads first, is starred)
      info.layers.length > 1 ? el("span", { class: "seg layers", title: "Layers: readings of the document (v)" }, ...info.layers.map((l) => el("button", {
        class: l.id === this.layer ? "on" : "", title: `layer ${short(l.id)}${l.primary ? " (primary: what search reads first)" : ""}`,
        onclick: () => this.open({ doc: info.doc, layer: l.id }, { quiet: true }) }, l.view + (l.primary ? "*" : "")))) : "",
      modes.length > 1 || this.mode === "hex" ? el("span", { class: "seg modes" }, ...modes.map((m) => el("button", { class: m === this.mode ? "on" : "",
        title: (MODES[m]?.title || m) + " (f)", onclick: () => this.setMode(m) }, MODES[m]?.label || m))) : "",
      el("span", { class: "chips" }),
      el("span", { class: "fetchnote", hidden: true }),
      el("button", { class: "entstat", title: "The entity layer: hover a name to see what it is, or a date to see what came before and after; click to select it and ask your agent. E shows all, known only, or none.",
        onclick: () => cycleEntityMode() }), el("span", { class: "status" }),
      // a search in plain English (#135): an agent reads the document and highlights what answers
      this.askBox(),
      // an explore map that starts here (#134): the one made from it before, else a new one
      el("button", { class: "explore-btn", title: "Explore from this document: a map of what's next to it, in a tab of its own",
        onclick: () => openPane("from", "doc:" + info.doc, this) }, "Explore"),
      el("button", { class: "icon-btn", "aria-label": "More: download, the original's bytes", "aria-haspopup": "menu",
        onclick: (ev) => showMenu(ev.currentTarget, this.menuItems()) }, "⋯"));
    const open = (d) => this.open("doc:" + d, { source: "user" });
    const groups = [];
    if (info.parent) groups.push(["In", [[info.parent.name || short(info.parent.doc), info.parent.doc]]]);
    if (info.children.length) groups.push([info.children.length > 1 ? "Attachments" : "Attachment", info.children.map((c) => [c.name || short(c.doc), c.doc])]);
    if (info.duplicates.length) groups.push([info.duplicates.length > 1 ? "Duplicates" : "Duplicate", info.duplicates.map((d) => [short(d), d])]);
    // how it relates to other documents (analysis.doc_links): replies from the headers, the rest estimated
    const REL = { "replies-to": ["Replies to", "Replies to"], "replied-by": ["Reply", "Replies"], "quotes": ["Quotes", "Quotes"],
                  "quoted-by": ["Quoted in", "Quoted in"], "version": ["Version", "Versions"], "copy": ["Same text", "Same text"] };
    for (const rel of Object.keys(REL)) {
      const xs = (info.related || []).filter((x) => x.rel === rel);
      if (!xs.length) continue;
      const pct = (x) => x.similarity != null ? ` (${Math.round(100 * Math.max(x.similarity, x.containment || 0))}% alike: an estimate)` : "";
      groups.push([REL[rel][xs.length > 1 ? 1 : 0], xs.slice(0, 6).map((x) => [(x.name || short(x.doc)) + (x.date ? " · " + String(x.date).slice(0, 10) : ""),
        x.doc, (x.name || x.doc) + pct(x)]).concat(xs.length > 6 ? [[`+${xs.length - 6} more`, null, "Ask your agent: graph show this document --doc-links"]] : [])]);
    }
    this.titlebar.replaceChildren(...[...this.head.children].filter((e) => e.matches(".pane-kind, .pane-title, .produced")).map((e) => e.cloneNode(true)));
    this.links.replaceChildren(...groups.map(([label, ds]) => el("span", { class: "grp" }, label + ":",
      ...ds.map(([t, d, tip]) => el("a", { title: tip || d, onclick: () => d && open(d) }, t)))),
      // all of it at once: its thread, family, copies, versions and bundles, with their parts, in a list pane
      ...(groups.length ? [el("a", { class: "partof", title: "Everything this document is part of, each with its parts, in a list pane",
        onclick: () => metaPane(["doc:" + info.doc, "--of"], this) }, "Everything it’s part of…")] : []));
    this.links.hidden = !groups.length;
    this.setFetchNote(this.fetchNote);          // the head was just rebuilt
    this.renderStrip();
    this.body.replaceChildren();
    this.body.className = "pane-body docview" + (this.mode === "page" ? " paged" : "");
    this.words = null;
    if (!layer) { this.body.append(el("p", { class: "hint", style: "padding:1em" }, "This document has no text layer: nothing here reads its format. " + (this.mode === "hex" ? "These are its bytes, exactly as given. " : "") + "Ask your agent what it is; it can look at the bytes, and show you its own reading of them, marked as such.")); }
    if (this.mode === "page") await this.renderPages();
    else if (this.mode === "flow") await this.renderFlow();
    else if (this.mode === "grid") await this.renderGrid();
    else if (this.mode === "hex") await this.renderHex();
    else if (layer) await this.renderText();
    this.renderAnnotations();
    this.renderNav();
    this.updateStatus();
    if (this.mode !== "page") this.shown();
    this.loadEntities();
    // long enough to want an outline: offered in the side panel (an outline made before is shown anyway)
    if (layer && this.textLen?.layer !== layer.id)
      layerText(layer.id).then((t) => { this.textLen = { layer: layer.id, n: t.cps.length }; if (this.layer === layer.id) this.renderAnnotations(); }).catch(() => {});
  }
  async setMode(m) { this.mode = m; await this.render(); }
  // the document theme changed: pages are drawn again (MuPDF inverts them),
  // only those in view at once; a presentation is restyled where it is
  docThemeChanged() {
    if (this.mode === "page" && this.pageEls) {
      this.observer?.disconnect();
      for (const p of this.pageEls) { p.querySelector("img")?.remove(); delete p.dataset.filled; }
      for (const p of this.pageEls) this.observer.observe(p);
    } else if (this.mode === "flow" && this.frame) this.frame.classList.toggle("own-colors", this.ownColors && docDark());
    this.drawBoxes();
  }
  pageURL(doc, n, px = this.pagePx) { return `/page/${doc}/${n}?w=${px}${docDark() ? "&dark=1" : ""}`; }

  // -- downloads, and the rest of the ⋯ menu ------------------------------------------------
  menuItems() {
    const info = this.info, layer = this.currentLayer(), modes = this.modes();
    const ext = (info.meta.name || "").match(/\.([A-Za-z0-9]{1,6})$/)?.[1]?.toLowerCase();
    const n = this.exportAnnotations().count;
    const items = [{ heading: "Download" },
      { label: "Original", hint: (ext ? "." + ext + " · " : "") + fmtSize(info.size), disabled: info.size == null,
        title: "The file exactly as it was collected", onclick: () => this.exportAs("original") },
      { label: "PDF", hint: info.meta.kind === "pdf" ? "the original" : info.pages ? "the pages" : "as formatted",
        disabled: !info.pages && !layer, title: info.pages ? "The pages as a PDF" : "The formatted view, laid out as pages", onclick: () => this.exportAs("pdf") },
      { label: "PDF with annotations", hint: n ? `${n} marked` : "none yet", disabled: !n || (!info.pages && !layer),
        title: "Tags, notes and highlights marked on the pages, notes as PDF comments (or numbered, at the end)", onclick: () => this.exportAs("annotated") },
      { label: "Text", hint: ".txt", disabled: !layer, title: "The extracted text of this layer: what search and your agent read", onclick: () => this.exportAs("text") }];
    items.push("-", { label: "What it's part of", hint: "a list", title: "Its thread, family, copies, versions and bundles, each with its parts, in a list pane beside it",
      onclick: () => metaPane(["doc:" + info.doc, "--of"], this) });
    if (bundlesOf(info.doc).some((b) => b.split)) items.push({ label: "Its splits", hint: "a list", title: "The ways it has been split into pieces, a row per piece",
      onclick: () => metaPane(["doc:" + info.doc, "--splits"], this) });
    if (info.pages) items.push("-", { label: "Crop blank margins", checked: cropMargins(), title: "Show only the part of each page with something on it, larger (for every paginated document)",
      onclick: () => setCropMargins(!cropMargins()) });
    if (modes.includes("hex") && modes.length > 1) items.push("-", this.mode === "hex"
      ? { label: "Back from the bytes", onclick: () => this.setMode(modes[0]) }
      : { label: "Show the original's bytes", hint: "hex", title: "The file's bytes, exactly as collected, sixteen to a row", onclick: () => this.setMode("hex") });
    return items;
  }
  // What a PDF with annotations shows: tags and notes on this layer's text
  // (or on regions of pages), and Claude's highlights in this pane.
  // Annotations on another layer can't be placed on these pages, so they're counted apart.
  exportAnnotations() {
    const doc = this.info.doc, A = adhoc.annotations, out = [], docLevel = [];
    let elsewhere = 0;
    const color = (t) => A.definitions.find((d) => d.tag === t)?.color;
    const place = (target, x) => {
      const sel = target?.select;
      if (!sel) return docLevel.push(x.tag ? "Tag on the document: " + x.text : "Note on the document, " + x.text);
      if (target.layer && target.layer !== this.layer && sel.char) return elsewhere++;
      if (sel.char) out.push({ ...x, range: sel.char });
      else if (sel.xywh) out.push({ ...x, region: { page: sel.page, xywh: sel.xywh } });
      else if (sel.page !== undefined) docLevel.push(`p. ${sel.page}: ${x.text}`);
      else elsewhere++;
    };
    for (const t of A.tags.filter((t) => t.target.doc === doc)) place(t.target, { text: t.tag, author: t.by, color: lighten(color(t.tag) || "#ffcc00"), tag: true });
    const notes = A.notes.filter((n) => n.target?.doc === doc);
    for (const n of notes.filter((n) => !n.parent || !notes.some((p) => p.note === n.parent))) {
      const replies = [], walk = (id) => notes.filter((r) => r.parent === id).forEach((r) => { replies.push(`${r.by}: ${r.body}`); walk(r.note); });
      walk(n.note);
      place(n.target, { text: [`${n.by}: ${n.body}`, ...replies].join("\n\n"), author: n.by, color: "#9cc2ff", note: true });
    }
    for (const b of bundlesOf(doc)) for (const p of b.parts.filter((p) => p.doc === doc && p.select?.char && (!p.layer || p.layer === this.layer)))
      out.push({ range: p.select.char, text: `In the bundle “${b.name}”` + (b.summary ? `: ${b.summary}` : ""), author: b.by, color: "#e3d4ff" });
    for (const h of this.highlights.filter((h) => !h.temp && h.label !== "annotation")) {
      if (h.range) out.push({ range: h.range, text: h.label || "highlight", author: "claude", color: "#ffc34d" });
      else if (h.region) out.push({ region: h.region, text: h.label || "highlight", author: "claude", color: "#ffc34d" });
    }
    // in document order, so notes are numbered as they're read
    const at = (a) => a.range ? a.range[0] : a.region.page * 1e9 + a.region.xywh[1] * 1e8;
    out.sort((a, b) => at(a) - at(b));
    return { list: out, docLevel, elsewhere, count: out.length + docLevel.length };
  }
  async exportAs(format) {
    const info = this.info, req = { doc: info.doc, format, layer: this.layer };
    const ann = format === "annotated" ? this.exportAnnotations() : null;
    toast(format === "original" ? "Saving the original…" : "Making the " + (format === "text" ? "text" : "PDF") + "…");
    try {
      if ((format === "pdf" || format === "annotated") && !info.pages) {
        req.html = await this.printHTML(ann);
        if (ann) {
          req.annots = ann.list.filter((a) => a.mark).map((a) => ({ mark: a.mark, color: a.color, text: a.text, author: a.author }));
          req.doc_note = ann.docLevel.join("\n\n");
        }
      } else if (ann) {
        // boxes on the pages, from the layer's geometry, as fractions of each page
        const geo = this.words?.geo || (this.currentLayer()?.geometry ? await geometry(this.layer) : []);
        req.annots = [];
        for (const a of ann.list) {
          if (a.region) {
            const [x, y, w, h] = a.region.xywh;
            req.annots.push({ page: a.region.page, kind: "region", boxes: [[x, y, x + w, y + h]], color: a.color, text: a.text, author: a.author });
            continue;
          }
          const byPage = new Map();
          for (const g of geo) if (g.start < a.range[1] && a.range[0] < g.end) (byPage.get(g.page) || byPage.set(g.page, []).get(g.page)).push(g.box);
          for (const [page, boxes] of byPage) req.annots.push({ page, boxes, color: a.color, text: a.text, author: a.author });
        }
        req.doc_note = ann.docLevel.join("\n\n");
      }
    } catch (e) { return toast("Couldn't make it: " + e.message); }
    const r = await exportRequest(req);
    if (r.error) return toast("Couldn't save: " + r.error);
    toast(savedTo(r) + (ann?.elsewhere ? ` (${ann.elsewhere} on another layer left out)` : ""));
  }
  // The document as HTML for MuPDF to lay out as pages: its presentation (or
  // its text, line by line), with annotations marked and notes numbered at the end.
  async printHTML(ann) {
    const info = this.info, layer = this.currentLayer();
    let d;
    if (layer?.presentation) {
      d = new DOMParser().parseFromString(await (await fetch("/presentation/" + layer.id)).text(), "text/html");
      d.querySelectorAll("link, script").forEach((x) => x.remove());
      // inline images are fetched here: MuPDF reaches nothing
      for (const img of d.querySelectorAll("img[src^='/']")) {
        try {
          const b = await (await fetch(img.getAttribute("src"))).blob();
          img.src = await new Promise((res) => { const fr = new FileReader(); fr.onload = () => res(fr.result); fr.readAsDataURL(b); });
        } catch { img.remove(); }
      }
    } else {
      const t = await layerText(layer.id);
      d = document.implementation.createHTMLDocument("");
      const art = d.createElement("article"); art.className = "adhoc-flow plain";
      let at = 0;
      for (const line of t.cps.join("").split("\n")) {
        const parts = line.split("\f");
        parts.forEach((part, i) => {
          if (i) { art.append(Object.assign(d.createElement("div"), { className: "pagebreak" })); at++; }
          const pEl = d.createElement("p"); pEl.dataset.o = at; pEl.textContent = part || "\u00a0";
          if (!part) pEl.dataset.empty = "";
          art.append(pEl); at += cpLen(part);
        });
        at++;
      }
      d.body.append(art);
    }
    const root = d.body, notes = [];
    if (ann) {
      const marked = [];
      // MuPDF's layout paints no inline backgrounds: each range's text gets a
      // color that stands for it (#01xxyy, all but black), and the host puts a
      // PDF highlight wherever that color landed (export.rs)
      ann.list.filter((a) => a.range).forEach((a, i) => {
        a.mark = i + 1;
        const last = wrapRange(root, ...a.range, () => {
          const m = d.createElement("span");
          m.style.color = "#01" + a.mark.toString(16).padStart(4, "0");
          return m;
        });
        if (last) marked.push([last, a]);
      });
      // numbers go in after every range is marked, so the offsets hold while marking
      for (const [last, a] of marked) {
        notes.push(a);
        const sup = d.createElement("sup"); sup.className = "nref"; sup.textContent = `[${notes.length}]`;
        last.after(sup);
      }
      for (const a of ann.list.filter((a) => a.region)) notes.push({ ...a, text: `p. ${a.region.page}, a region: ${a.text}` });
    }
    const esc = (t) => t.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
    const meta = [info.meta.kind, info.dated?.date && fmtDate(info.dated.date)].filter(Boolean).join(" · ");
    const end = ann && (notes.length || ann.docLevel.length) ? `<section class="notes"><h2>Annotations</h2>` +
      (ann.docLevel.length ? `<p class="doclevel">${ann.docLevel.map(esc).join("<br>")}</p>` : "") +
      `<ol>${notes.map((a) => `<li><b>${esc(a.tag ? "Tag: " + a.text : a.note ? "Note" : "Highlight")}</b>${a.tag ? "" : " " + esc(a.text).replace(/\n/g, "<br>")}` +
        `<span class="by"> (${esc(a.author || "")})</span></li>`).join("")}</ol></section>` : "";
    return `<!doctype html><html><head><meta charset="utf-8"><style>${PRINT_CSS}</style></head><body>` +
      `<header class="doc-head"><div class="t">${esc(this.title())}</div><div class="m">${esc(meta)}</div></header>` +
      root.innerHTML + end + `</body></html>`;
  }

  // page mode: MuPDF images plus an invisible text layer from geometry
  async renderPages() {
    const info = this.info;
    const wrap = el("div", { class: "pages" });
    this.body.append(wrap);
    // the image is drawn at its own size, pixel for pixel: a page image the
    // web view has to scale (up or down) loses its antialiasing
    const dpr = devicePixelRatio || 1, avail = Math.max(300, Math.min(this.body.clientWidth - 30, 1100));
    const gen = this.pagesGen = (this.pagesGen || 0) + 1;
    // Cropping blank margins: each page is shown through a window onto its
    // ink (the host finds it, api/margins). Every page keeps one scale, so
    // type is the same size throughout: the widest ink known fits the pane.
    // The first pages' margins come before layout; the rest are guessed
    // from them and set as they arrive (fillMargins).
    this.crops = null;
    if (cropMargins()) {
      this.crops = new Array(info.pages.length).fill(null);
      await this.fetchMargins(1, Math.min(info.pages.length, 4));
    }
    const known = (this.crops || []).filter(Boolean);
    this.cropGuess = known.length ? [0, 1, 2, 3].map((k) => (k < 2 ? Math.min : Math.max)(...known.map((c) => c[k]))) : [0, 0, 1, 1];
    if (this.crops) {
      const inkW = Math.max(...info.pages.map(([w], i) => { const c = this.crops[i] || this.cropGuess; return w * (c[2] - c[0]); }));
      this.scale = avail / inkW;              // CSS pixels per point
    }
    this.pagePx = Math.round(avail * dpr);
    this.bodyWidth = this.body.clientWidth;
    this.pageEls = info.pages.map(([w, h], i) => {
      // uncropped, every page is the pane's width, as before
      const W = this.crops ? Math.round(this.scale * w * dpr) / dpr : this.pagePx / dpr;
      const p = el("div", { class: "page", "data-page": i + 1, "data-px": Math.round(W * dpr), style: `width:${W}px;height:${(W * h) / w}px` });
      const slot = el("div", { class: "pageslot" }, el("div", { class: "pageclip" }, p), el("span", { class: "pageno" }, String(i + 1)));
      wrap.append(slot);
      this.placePage(p);
      return p;
    });
    this.pageWidth = this.pagePx / dpr;
    if (this.crops) this.fillMargins(gen);
    // Page images first: the text layer over them can arrive later.
    this.observer?.disconnect();
    this.observer = new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting) this.fillPage(e.target);
    }, { root: this.body, rootMargin: "800px 0px" });
    for (const p of this.pageEls) this.observer.observe(p);
    wrap.addEventListener("mouseup", (ev) => this.onMouseUp(ev, document));
    this.setupRegionSelect(wrap);
    const layer = this.currentLayer();
    if (layer?.geometry) {
      // The viewer answers one request at a time: ask for the words only once the first
      // page is showing, or they would be answered first and the page would wait (docs/VIEWER.md)
      if (!cache.geometry[layer.id]) await Promise.race([this.firstPage, new Promise((r) => setTimeout(r, 1500))]);
      if (gen !== this.pagesGen) return;
      const [geo, t] = await Promise.all([geometry(layer.id), layerText(layer.id)]);
      if (gen !== this.pagesGen) return;
      this.words = { geo, cps: t.cps };
      for (const p of this.pageEls) if (p.dataset.filled) this.fillWords(p);
    }
  }

  // the window onto a page: its crop (or all of it), on whole device pixels, centered
  placePage(p) {
    const dpr = devicePixelRatio || 1, n = Number(p.dataset.page);
    const c = this.crops ? this.crops[n - 1] || this.cropGuess : [0, 0, 1, 1];
    const W = parseFloat(p.style.width), H = parseFloat(p.style.height);     // no layout read: this runs per page
    const snap = (v) => Math.round(v * dpr) / dpr;
    const x0 = snap(c[0] * W), y0 = snap(c[1] * H), cw = snap(c[2] * W) - x0, ch = snap(c[3] * H) - y0;
    const clip = p.parentElement;
    Object.assign(clip.style, { width: cw + "px", height: ch + "px" });
    Object.assign(p.style, { marginLeft: -x0 + "px", marginTop: -y0 + "px" });
    clip.parentElement.style.marginLeft = Math.max(0, snap((this.bodyWidth - cw) / 2)) + "px";
  }
  async fetchMargins(from, to) {
    const r = await getJSON(`/api/margins/${this.info.doc}?from=${from}&to=${to}`).catch(() => null);
    r?.boxes.forEach((b, i) => { if (this.crops) this.crops[from - 1 + i] = b; });
  }
  // The rest of the pages' margins, a batch at a time; a page above the view
  // that changes height moves the scroll with it, so what's shown stays put.
  async fillMargins(gen) {
    const n = this.info.pages.length;
    for (let from = 5; from <= n; from += 24) {
      const to = Math.min(n, from + 23);
      await this.fetchMargins(from, to);
      if (gen !== this.pagesGen || !this.crops) return;
      // all reads, then all writes, then one read: a layout per batch, not per page
      const ps = this.pageEls.slice(from - 1, to), st = this.body.scrollTop;
      const before = ps.map((p) => [p.parentElement.offsetTop, p.parentElement.offsetHeight]);
      ps.forEach((p) => this.placePage(p));
      const shift = ps.reduce((d, p, i) => d + (before[i][0] + before[i][1] <= st ? p.parentElement.offsetHeight - before[i][1] : 0), 0);
      if (shift) this.body.scrollTop = st + shift;
    }
  }
  // where a page's window is, in the pane's scrolled content
  pageTop(p) { return p.parentElement.offsetTop; }

  fillPage(p) {
    if (p.dataset.filled) return;
    p.dataset.filled = "1";
    const n = Number(p.dataset.page);
    const img = el("img", { src: this.pageURL(this.info.doc, n, p.dataset.px), draggable: "false", alt: "" });
    img.addEventListener("load", () => this.shown(), { once: true });
    p.prepend(img);
    if (this.words) this.fillWords(p);
  }
  fillWords(p) {
    if (p.querySelector(".words")) return;
    const n = Number(p.dataset.page);
    const words = el("div", { class: "words" });
    const H = p.clientHeight, W = p.clientWidth;
    for (const g of this.words.geo) {
      if (g.page !== n) continue;
      const [x0, y0, x1, y1] = g.box;
      const span = el("span", { class: "w" + (g.conf !== undefined && g.conf < 0.6 ? " lowconf" : ""), "data-s": g.start,
        style: `left:${x0 * 100}%;top:${y0 * 100}%;font-size:${(y1 - y0) * H}px` });
      span.textContent = this.words.cps.slice(g.start, g.end).join("");
      span.dataset.w = (x1 - x0) * W;
      words.append(span);
    }
    p.append(words);
    requestAnimationFrame(() => {
      for (const s of words.children) {
        const natural = s.getBoundingClientRect().width;
        if (natural > 0) s.style.transform = `scaleX(${Number(s.dataset.w) / natural})`;
      }
    });
    this.drawBoxes();
  }
  shown() {
    this.firstPageShown?.();
    if (this.openedAt === null) return;
    this.timings = [...(this.timings || []).slice(-49), Math.round(performance.now() - this.openedAt)];
    this.openedAt = null;
    this.prefetch();
  }
  // Warm the viewer's page cache with the next document's first page.
  async prefetch() {
    const s = this.sequence;
    if (!s || s.position + 1 >= s.items.length || !this.pageWidth) return;
    try {
      const info = await docInfo(parseLoc(s.items[s.position + 1]).doc);
      if (!info.pages) return;
      await fetch(this.pageURL(info.doc, 1));
      // then its words, so the text layer is there as soon as it opens: but not a long
      // document's, which would hold up a page the user asks for meanwhile
      const layer = info.layers.find((l) => l.primary) || info.layers[0];
      if (layer?.geometry && info.pages.length <= 40) await Promise.all([geometry(layer.id), layerText(layer.id)]);
    } catch {}
  }
  boxesFor(s, e) {
    if (!this.words) return [];
    return this.words.geo.filter((g) => g.start < e && s < g.end);
  }
  drawBoxes() {
    if (this.mode === "grid") return this.paintCells();
    if (this.mode === "hex") return this.paintHex();
    if (this.mode === "page") {
      for (const p of this.pageEls || []) p.querySelectorAll(".box").forEach((b) => b.remove());
      const draw = (s, e, cls) => {
        for (const g of this.boxesFor(s, e)) {
          const p = this.pageEls[g.page - 1];
          if (!p) continue;
          const [x0, y0, x1, y1] = g.box;
          p.append(el("div", { class: "box " + cls, style: `left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%` }));
        }
      };
      for (const h of this.highlights) if (h.range) draw(...h.range, this.hlClass(h));
      for (const mk of this.marks) if (mk.select?.char && mk.layer === this.layer) draw(...mk.select.char, "mark");
      for (const h of this.highlights) if (h.region) this.drawRegion(h.region, this.hlClass(h));
      for (const x of this.shownEntities()) draw(x.start, x.end, markClass(x));
    } else {
      const root = this.textRoot();
      if (!root) return;
      const container = root.ownerDocument === document ? this.body : root.ownerDocument.body;
      container.querySelectorAll(".hlbox").forEach((b) => b.remove());
      if (getComputedStyle(container).position === "static") container.style.position = "relative";
      for (const h of this.highlights) if (h.range) drawRangeBoxes(container, null, root, ...h.range, this.hlClass(h));
      for (const mk of this.marks) if (mk.select?.char && mk.layer === this.layer) drawRangeBoxes(container, null, root, ...mk.select.char, "mark");
      const index = markedIndex(root);
      for (const x of this.shownEntities()) drawRangeBoxes(container, null, root, x.start, x.end, markClass(x), index);
    }
  }
  drawRegion(r, cls) {
    const p = this.pageEls?.[r.page - 1];
    if (!p) return;
    const [x, y, w, h] = r.xywh;
    p.append(el("div", { class: "region box " + cls, style: `left:${x * 100}%;top:${y * 100}%;width:${w * 100}%;height:${h * 100}%` }));
  }
  setupRegionSelect(wrap) {
    // Alt-drag on a page selects a region: a page plus xywh locator.
    let start = null, box = null, page = null;
    wrap.addEventListener("mousedown", (ev) => {
      if (!ev.altKey) return;
      page = ev.target.closest(".page");
      if (!page) return;
      ev.preventDefault();
      const r = page.getBoundingClientRect();
      start = [(ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height];
      box = el("div", { class: "region" });
      page.append(box);
    });
    wrap.addEventListener("mousemove", (ev) => {
      if (!start) return;
      const r = page.getBoundingClientRect();
      const cur = [(ev.clientX - r.left) / r.width, (ev.clientY - r.top) / r.height];
      const x = Math.min(start[0], cur[0]), y = Math.min(start[1], cur[1]);
      this.region = { x, y, w: Math.abs(cur[0] - start[0]), h: Math.abs(cur[1] - start[1]) };
      Object.assign(box.style, { left: x * 100 + "%", top: y * 100 + "%", width: this.region.w * 100 + "%", height: this.region.h * 100 + "%" });
    });
    window.addEventListener("mouseup", () => {
      if (!start) return;
      const n = Number(page.dataset.page), g = this.region;
      start = null;
      if (g && g.w > 0.005 && g.h > 0.005) {
        const round = (v) => Math.round(v * 10000) / 10000;
        this.selection = { doc: this.info.doc, select: { page: n, xywh: [g.x, g.y, g.w, g.h].map(round) } };
        changed();
      } else box.remove();
    });
  }

  // flow mode: the layer's presentation, in a frame where no script runs
  async renderFlow() {
    const frame = el("iframe", { class: "web", src: "/presentation/" + this.layer + (docDark() ? "?doc=dark" : "") });
    this.body.append(frame);
    this.frame = frame;
    await new Promise((res) => frame.addEventListener("load", res, { once: true }));
    const d = frame.contentDocument;
    themeFrame(frame);
    // colors of its own (an HTML body) can't be given dark ones: then the frame is inverted
    this.ownColors = !!d.querySelector("[style*='color'], [bgcolor], [color], [style*='background']");
    frame.classList.toggle("own-colors", this.ownColors && docDark());
    d.addEventListener("mousedown", () => focus(this.id), true);   // events in a frame don't reach the pane
    d.addEventListener("mouseup", (ev) => this.onMouseUp(ev, d));
    d.addEventListener("keydown", onKey);
    d.addEventListener("scroll", () => this.onScroll());
    this.watchHover(d, d.body, frame);
    this.drawBoxes();
  }

  // text mode: the layer text, one line per element
  async renderText() {
    const layer = this.currentLayer();
    const [t, segs] = await Promise.all([layerText(layer.id), segments(layer.id)]);
    const noteKinds = ["footnote", "endnote", "comment", "header-footer"];   // a .docx's text outside its body
    const lineKinds = segs.filter((s) => ["header", "quoted", "signature", ...noteKinds].includes(s.kind));
    const titles = new Map(segs.filter((s) => noteKinds.includes(s.kind) && s.title).map((s) => [s.start, s.title]));
    const raised = segs.filter((s) => s.kind === "note-ref" || s.kind === "note-mark");   // footnote numbers
    const labels = new Map(segs.filter((s) => s.kind === "line").map((s) => [s.start, s.label]));
    const box = el("div", { class: "textmode" });
    let pos = 0, page = 1;
    for (const pageText of t.text.split("\f")) {
      if (page > 1) box.append(el("div", { class: "pagebreak", "data-page": page }));
      for (const line of pageText.split("\n")) {
        const n = cpLen(line);
        const kinds = lineKinds.filter((s) => s.start <= pos && pos < s.end).map((s) => s.kind);
        const div = el("div", { class: "ln " + kinds.join(" ") });
        if (titles.has(pos)) div.dataset.title = titles.get(pos);   // shown by CSS, so selections don't take it
        const lbl = labels.get(pos);
        if (lbl) div.append(el("span", { class: "lbl" }, lbl));
        // spans carry their offsets; a footnote number is a span of its own, raised
        const end = pos + n, cps = [...line];
        const cuts = [...new Set([pos, end, ...raised.flatMap((s) => [s.start, s.end]).filter((x) => pos < x && x < end)])].sort((a, b) => a - b);
        for (let i = 0; i + 1 < cuts.length || (i === 0 && n === 0); i++) {
          const a = cuts[i], b = cuts[i + 1] ?? a;
          const span = el("span", { "data-s": a });
          span.textContent = cps.slice(a - pos, b - pos).join("");
          div.append(raised.some((s) => s.start <= a && b <= s.end && a < b) ? el("sup", {}, span) : span);
        }
        box.append(div);
        pos += n + 1;
      }
      page++;
    }
    this.body.append(box);
    box.addEventListener("mouseup", (ev) => this.onMouseUp(ev, document));
    this.drawBoxes();
  }
  // grid mode: one sheet at a time as a table, built from the layer text
  // (sheets are pages, rows lines, cells tab-separated). Cells are selected
  // as rectangles: a sheet plus cells locator, with its text as the quote.
  async renderGrid() {
    const layer = this.currentLayer();
    const [t, segs] = await Promise.all([layerText(layer.id), segments(layer.id)]);
    let sheets = segs.filter((x) => x.kind === "sheet").map((x) => ({ name: x.name, start: x.start, end: x.end }));
    if (!sheets.length) {
      let pos = 0;
      sheets = t.text.split("\f").map((p, i) => { const n = cpLen(p), sh = { name: null, label: `Sheet ${i + 1}`, start: pos, end: pos + n }; pos += n + 1; return sh; });
    }
    const keep = this.grid?.layer === layer.id ? this.grid : null;
    this.grid = { layer: layer.id, cps: t.cps, sheets, sheet: keep ? keep.sheet : 0, anchor: keep?.anchor || null, focus: keep?.focus || null };
    this.drawSheet();
  }
  drawSheet(minRows = 0) {
    const g = this.grid, sh = g.sheets[g.sheet];
    // rows of cells, each with its char range
    const rows = [];
    let row = [], cellStart = sh.start, text = "";
    for (let i = sh.start; i <= sh.end; i++) {
      const c = i < sh.end ? g.cps[i] : "\n";
      if (c === "\t" || c === "\n") {
        row.push({ s: cellStart, e: i, text });
        cellStart = i + 1; text = "";
        if (c === "\n") { rows.push(row); row = []; }
      } else text += c;
    }
    g.rows = rows;
    g.ncols = Math.max(1, ...rows.map((r) => r.length));
    const limit = Math.max(MAX_GRID_ROWS, minRows + 100);
    const table = el("table", { class: "grid" });
    const head = el("tr", {}, el("th", { class: "corner" }));
    for (let c = 0; c < g.ncols; c++) head.append(el("th", { class: "col", "data-c": c }, colName(c)));
    const tbody = el("tbody");
    table.append(el("thead", {}, head), tbody);
    g.cells = [];
    rows.slice(0, limit).forEach((r, ri) => {
      const tr = el("tr", {}, el("th", { class: "row", "data-r": ri }, String(ri + 1)));
      const els = [];
      for (let c = 0; c < g.ncols; c++) {
        const cell = r[c];
        const td = el("td", { "data-r": ri, "data-c": c });
        if (cell?.text) {
          td.append(el("span", { "data-s": cell.s }, cell.text));
          if (cell.text.length > 40) td.title = cell.text;
          if (/^-?[\d,]*\.?\d+(e[-+]?\d+)?%?$/i.test(cell.text.trim())) td.className = "num";
        }
        tr.append(td);
        els.push(td);
      }
      g.cells.push(els);
      tbody.append(tr);
    });
    const tabs = g.sheets.length > 1 ? el("div", { class: "sheet-tabs" }, ...g.sheets.map((x, i) =>
      el("button", { class: i === g.sheet ? "on" : "", onclick: () => { this.setSheet(i); this.drawSheet(); this.updateStatus(); changed(); } }, x.name ?? x.label))) : null;
    const more = rows.length > limit ? el("p", { class: "hint", style: "padding:0 8px" },
      `Showing the first ${limit} of ${rows.length} rows; search or text mode reaches the rest.`) : null;
    const wrap = el("div", { class: "gridwrap" }, table);
    this.body.replaceChildren(...[tabs, wrap, more].filter(Boolean));
    this.setupCellSelect(table);
    this.paintCells();
  }
  // a cell selection belongs to its sheet: switching sheets drops it
  setSheet(i) {
    const g = this.grid;
    g.sheet = i;
    g.anchor = g.focus = null;
    if (this.selection?.select?.cells) this.selection = null;
  }
  setupCellSelect(table) {
    const g = this.grid;
    const at = (ev) => {
      const t = ev.target.closest("td,th");
      if (!t) return null;
      const r = t.dataset.r !== undefined ? Number(t.dataset.r) : null, c = t.dataset.c !== undefined ? Number(t.dataset.c) : null;
      return { r, c, th: t.tagName === "TH" };
    };
    let dragging = false;
    table.addEventListener("mousedown", (ev) => {
      const p = at(ev);
      if (!p || ev.button !== 0) return;
      ev.preventDefault();
      focus(this.id);
      const last = g.rows.length - 1, lastCol = g.ncols - 1;
      if (p.th && p.r === null && p.c === null) { g.anchor = [0, 0]; g.focus = [last, lastCol]; }         // corner: all
      else if (p.th && p.r !== null) { if (!ev.shiftKey || !g.anchor) g.anchor = [p.r, 0]; g.focus = [p.r, lastCol]; }   // a row
      else if (p.th) { if (!ev.shiftKey || !g.anchor) g.anchor = [0, p.c]; g.focus = [last, p.c]; }      // a column
      else { if (!ev.shiftKey || !g.anchor) g.anchor = [p.r, p.c]; g.focus = [p.r, p.c]; dragging = true; }
      this.paintCells();
      if (!dragging) this.cellsSelected();
    });
    table.addEventListener("mouseover", (ev) => {
      if (!dragging) return;
      const p = at(ev);
      if (p && !p.th) { g.focus = [p.r, p.c]; this.paintCells(); }
    });
    window.addEventListener("mouseup", () => { if (dragging) { dragging = false; this.cellsSelected(); } });
  }
  rect() {
    const g = this.grid;
    if (!g?.anchor) return null;
    const [r0, r1] = [g.anchor[0], g.focus[0]].sort((a, b) => a - b), [c0, c1] = [g.anchor[1], g.focus[1]].sort((a, b) => a - b);
    return { r0, r1, c0, c1 };
  }
  rectText(x) {
    const out = [];
    for (let r = x.r0; r <= x.r1; r++) {
      const row = [];
      for (let c = x.c0; c <= x.c1; c++) row.push(this.grid.rows[r]?.[c]?.text ?? "");
      out.push(row.join("\t"));
    }
    return out.join("\n");
  }
  cellsSelected() {
    const x = this.rect(), sh = this.grid.sheets[this.grid.sheet];
    if (!x) return;
    const ref = colName(x.c0) + (x.r0 + 1) + (x.r0 === x.r1 && x.c0 === x.c1 ? "" : ":" + colName(x.c1) + (x.r1 + 1));
    const select = sh.name !== null ? { sheet: sh.name, cells: ref } : { cells: ref };
    this.selection = { doc: this.info.doc, layer: this.layer, select, quote: { exact: this.rectText(x) } };
    this.updateStatus();
    changed();
  }
  moveCell(key, extend) {
    const g = this.grid;
    if (!g?.rows.length) return;
    const d = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[key];
    const from = g.focus || [0, 0];
    const to = [Math.min(Math.max(from[0] + d[0], 0), g.rows.length - 1), Math.min(Math.max(from[1] + d[1], 0), g.ncols - 1)];
    if (!extend || !g.anchor) g.anchor = to;
    g.focus = to;
    this.paintCells();
    g.cells[to[0]]?.[to[1]]?.scrollIntoView({ block: "nearest", inline: "nearest" });
    this.cellsSelected();
  }
  // selection, highlights and marks on the current sheet
  paintCells() {
    const g = this.grid;
    if (!g?.cells) return;
    const sh = g.sheets[g.sheet];
    for (const row of g.cells) for (const td of row) td.classList.remove("sel", "hl", "hlcur", "mark", "cur");
    const paintRect = (x, cls) => {
      for (let r = x.r0; r <= Math.min(x.r1, g.cells.length - 1); r++)
        for (let c = x.c0; c <= x.c1; c++) g.cells[r]?.[c]?.classList.add(cls);
    };
    const paintChars = (s, e, cls) => {
      if (e <= sh.start || s >= sh.end) return;
      g.rows.forEach((row, r) => row.forEach((cell, c) => {
        if (cell.s < e && s < Math.max(cell.e, cell.s + 1)) g.cells[r]?.[c]?.classList.add(cls);
      }));
    };
    const paint = (x, cls) => {
      if (x.cells) {
        if ((x.cells.sheet ?? null) !== null ? x.cells.sheet !== sh.name : g.sheet !== 0) return;
        const r = parseCells(x.cells.cells);
        if (r) paintRect(r, cls);
      } else if (x.range) paintChars(...x.range, cls);
    };
    for (const h of this.highlights) { paint(h, "hl"); if (h === this.hlCur) paint(h, "hlcur"); }
    for (const mk of this.marks) if (mk.layer === this.layer) paint({ range: mk.select?.char, cells: mk.select?.cells && mk.select }, "mark");
    const x = this.rect();
    if (x) { paintRect(x, "sel"); g.cells[g.focus[0]]?.[g.focus[1]]?.classList.add("cur"); }
  }
  scrollToCells(sel) {
    const g = this.grid;
    if (!g) return;
    let target = null, sheet = g.sheet;
    if (sel.cells) {
      sheet = sel.sheet !== undefined ? g.sheets.findIndex((x) => x.name === sel.sheet) : 0;
      const r = parseCells(sel.cells);
      if (sheet < 0 || !r) return;
      target = [r.r0, r.c0];
    } else if (sel.char) {
      sheet = g.sheets.findIndex((x) => x.start <= sel.char[0] && sel.char[0] <= x.end);
      if (sheet < 0) return;
    } else if (sel.page) {
      sheet = Math.min((Array.isArray(sel.page) ? sel.page[0] : sel.page) - 1, g.sheets.length - 1);
    }
    if (sheet !== g.sheet) this.setSheet(sheet);
    if (sel.char) {
      this.drawSheet();
      g.rows.forEach((row, r) => row.forEach((cell, c) => { if (!target && cell.s <= sel.char[0] && sel.char[0] <= cell.e) target = [r, c]; }));
    }
    this.drawSheet(target ? target[0] : 0);
    if (target) g.cells[target[0]]?.[target[1]]?.scrollIntoView({ block: "center", inline: "center" });
    this.updateStatus();
  }
  gridStatus() {
    const g = this.grid, sh = g.sheets[g.sheet];
    const tr = this.body.querySelectorAll("tbody tr");
    const top = this.body.getBoundingClientRect().top, bottom = top + this.body.clientHeight;
    const vis = [...tr].filter((r) => { const b = r.getBoundingClientRect(); return b.bottom > top && b.top < bottom; });
    const name = sh.name ?? sh.label;
    if (vis.length) {
      const a = Number(vis[0].firstChild.dataset.r) + 1, b = Number(vis[vis.length - 1].firstChild.dataset.r) + 1;
      this.visible = { sheet: name, rows: [a, b] };
    }
    const sel = this.selection?.select?.cells;
    return `${name} · ${g.rows.length} rows` + (sel ? ` · ${sel} selected` : "");
  }

  // hex mode: the original's bytes, sixteen to a row: offset, hex, and the
  // printable ASCII among them (the display rule for bytes, docs/DATA.md). Rows
  // are drawn only around what's in view, from chunks fetched as needed, so
  // a large file is never read whole. A drag selects bytes: a bytes=a,b
  // locator, fingerprinted by whoever resolves it.
  async renderHex() {
    const size = this.info.size || 0, rows = Math.ceil(size / 16);
    const ROW = 18, MAXH = 8e6;              // past MAXH px, scroll position maps to rows proportionally
    const spacer = el("div", { class: "hex-spacer", style: `height:${Math.min(rows * ROW, MAXH) + 8}px` });
    const win = el("div", { class: "hex-rows" });
    spacer.append(win);
    const box = el("div", { class: "hexmode" }, spacer);
    const keep = this.hex?.doc === this.info.doc ? this.hex : null;
    this.hex = { doc: this.info.doc, size, rows, ROW, H: Math.min(rows * ROW, MAXH), scaled: rows * ROW > MAXH, win, spacer, first: -1, count: 0,
                 anchor: keep?.anchor ?? null, focus: keep?.focus ?? null, chunks: new Map() };
    this.body.append(box);
    if (!size) { win.append(el("p", { class: "hint" }, "The original is empty.")); return; }
    this.setupByteSelect(win);
    await this.drawHex();
  }
  // where the rows start in the pane's scrolling (below the hint, if any)
  hexOrigin() { return this.hex.spacer.getBoundingClientRect().top - this.body.getBoundingClientRect().top + this.body.scrollTop; }
  hexView() {
    const x = this.hex, viewRows = Math.ceil(this.body.clientHeight / x.ROW) + 1;
    const st = Math.max(0, this.body.scrollTop - this.hexOrigin());
    let top;
    if (!x.scaled) top = Math.floor(st / x.ROW);
    else top = Math.round(st / Math.max(1, x.H - this.body.clientHeight) * Math.max(0, x.rows - viewRows + 1));
    return { top: Math.max(0, Math.min(top, x.rows - 1)), viewRows, st };
  }
  async drawHex() {
    const x = this.hex;
    if (!x || !x.size) return;
    const { top, viewRows, st } = this.hexView();
    const pad = x.scaled ? 0 : 32;
    const first = Math.max(0, top - pad), count = Math.min(x.rows - first, viewRows + 2 * pad);
    // in a scaled view the rows ride along with the scroll position; otherwise each row has its place
    x.win.style.top = (x.scaled ? st - (top - first) * x.ROW : first * x.ROW) + "px";
    if (!x.scaled && first === x.first && count === x.count) return;
    if (x.scaled && first === x.first && count === x.count && x.win.dataset.st === String(st)) return;
    x.first = first; x.count = count; x.win.dataset.st = String(st);
    const a = first * 16, b = Math.min(x.size, (first + count) * 16);
    const need = [];
    for (let c = Math.floor(a / HEX_CHUNK); c * HEX_CHUNK < b; c++) need.push(c);
    let got;
    try { got = await Promise.all(need.map((c) => byteChunk(x.doc, c))); }
    catch (e) { x.win.replaceChildren(el("p", { class: "hint" }, "Can't read the bytes: " + e.message)); return; }
    if (this.hex !== x || x.first !== first || x.count !== count) return;      // scrolled on meanwhile
    const byteAt = (o) => got[Math.floor(o / HEX_CHUNK) - need[0]]?.[o % HEX_CHUNK];
    const frag = document.createDocumentFragment();
    const width = Math.max(8, (x.size - 1).toString(16).length);
    for (let r = first; r < first + count; r++) {
      const row = el("div", { class: "hx-row" }, el("span", { class: "hx-off" }, (r * 16).toString(16).padStart(width, "0")));
      const hex = el("span", { class: "hx-hex" }), asc = el("span", { class: "hx-asc" });
      for (let i = 0; i < 16; i++) {
        const o = r * 16 + i;
        if (o >= x.size) break;
        const v = byteAt(o);
        hex.append(el("span", { "data-b": o, class: i === 8 ? "gap" : "" }, v.toString(16).padStart(2, "0")));
        asc.append(el("span", { "data-b": o }, v >= 0x20 && v < 0x7f ? String.fromCharCode(v) : "."));
      }
      row.append(hex, asc);
      frag.append(row);
    }
    x.win.replaceChildren(frag);
    this.paintHex();
    this.updateStatus();
  }
  // the selected range, [a, b), or null
  byteSel() {
    const x = this.hex;
    if (!x || x.anchor === null || x.focus === null) return null;
    return [Math.min(x.anchor, x.focus), Math.max(x.anchor, x.focus) + 1];
  }
  paintHex() {
    const x = this.hex;
    if (!x) return;
    const ranges = [...this.highlights.filter((h) => h.bytes).flatMap((h) => h === this.hlCur ? [[h.bytes, "hl"], [h.bytes, "hlcur"]] : [[h.bytes, "hl"]]),
                    ...this.marks.filter((m) => m.doc === x.doc && m.select?.bytes).map((m) => [m.select.bytes, "mark"])];
    const sel = this.byteSel();
    if (sel) ranges.push([sel, "sel"]);
    for (const c of x.win.querySelectorAll("[data-b]")) {
      const o = Number(c.dataset.b);
      c.classList.remove("hl", "hlcur", "mark", "sel");
      for (const [[a, b], cls] of ranges) if (a <= o && o < b) c.classList.add(cls);
    }
  }
  setupByteSelect(win) {
    const x = this.hex;
    const at = (ev) => { const t = ev.target.closest("[data-b]"); return t ? Number(t.dataset.b) : null; };
    let dragging = false;
    win.addEventListener("mousedown", (ev) => {
      const o = at(ev);
      if (o === null || ev.button !== 0) return;
      ev.preventDefault();
      focus(this.id);
      if (ev.shiftKey && x.anchor !== null) x.focus = o;
      else x.anchor = x.focus = o;
      dragging = true;
      this.paintHex();
    });
    win.addEventListener("mouseover", (ev) => {
      if (!dragging) return;
      const o = at(ev);
      if (o !== null && o !== x.focus) { x.focus = o; this.paintHex(); }
    });
    const up = () => {
      if (!dragging) return;
      dragging = false;
      document.removeEventListener("mouseup", up);
      if (this.hex !== x) return;
      const r = this.byteSel();
      this.selection = r && { doc: this.info.doc, select: { bytes: r } };
      this.updateStatus();
      changed();
    };
    win.addEventListener("mousedown", (ev) => { if (at(ev) !== null && ev.button === 0) document.addEventListener("mouseup", up); });
  }
  scrollToByte(o) {
    const x = this.hex;
    if (!x) return;
    const r = Math.floor(o / 16), viewH = this.body.clientHeight, origin = this.hexOrigin();
    if (!x.scaled) this.body.scrollTop = Math.max(0, origin + r * x.ROW - viewH / 3);
    else {
      const viewRows = Math.ceil(viewH / x.ROW) + 1;
      this.body.scrollTop = origin + Math.max(0, r - 2) / Math.max(1, x.rows - viewRows + 1) * Math.max(1, x.H - viewH);
    }
    return this.drawHex();
  }
  hexStatus() {
    const x = this.hex;
    if (!x.size) return "0 bytes";
    const { top, viewRows } = this.hexView();
    const a = top * 16, b = Math.min(x.size, (top + viewRows) * 16);
    this.visible = { bytes: [a, b] };
    const sel = this.byteSel();
    return `0x${a.toString(16)} · ${x.size.toLocaleString()} bytes` + (sel ? ` · ${sel[1] - sel[0]} selected (0x${sel[0].toString(16)}–0x${sel[1].toString(16)})` : "");
  }
  // the selected bytes as hex, for copying
  async byteSelText() {
    const r = this.byteSel();
    if (!r || r[1] - r[0] > 1 << 20) return null;
    const out = [];
    for (let c = Math.floor(r[0] / HEX_CHUNK); c * HEX_CHUNK < r[1]; c++) {
      const b = await byteChunk(this.hex.doc, c);
      for (let i = 0; i < b.length; i++) { const o = c * HEX_CHUNK + i; if (r[0] <= o && o < r[1]) out.push(b[i].toString(16).padStart(2, "0")); }
    }
    return out.join(" ");
  }
  // where a mention is in the window (null when off screen, with visible)
  mentionRect(x, visible = false) {
    let r = null;
    if (this.mode === "page") {
      const g = this.boxesFor(x.start, x.end)[0], pg = g && this.pageEls?.[g.page - 1];
      if (pg) {
        const b = pg.getBoundingClientRect(), [x0, y0, x1, y1] = g.box;
        r = { left: b.left + x0 * b.width, top: b.top + y0 * b.height, right: b.left + x1 * b.width, bottom: b.top + y1 * b.height };
      }
    } else {
      const root = this.textRoot(), rc = root && rangeRects(root, x.start, x.end)[0];
      if (rc) {
        const off = this.mode === "flow" && this.frame ? this.frame.getBoundingClientRect() : { left: 0, top: 0 };
        r = { left: rc.left + off.left, top: rc.top + off.top, right: rc.right + off.left, bottom: rc.bottom + off.top };
      }
    }
    if (!r || !visible) return r;
    const v = this.body.getBoundingClientRect();
    return r.bottom > v.top && r.top < v.bottom && r.right > v.left && r.left < v.right ? r : null;
  }
  textRoot() {
    if (this.mode === "flow") return this.frame?.contentDocument?.body;
    if (this.mode === "text") return $(".textmode", this.body);
    return null;
  }

  onMouseUp(ev, doc) {
    if (ev.altKey) return;
    const click = this.downAt && Math.hypot(ev.clientX - this.downAt[0], ev.clientY - this.downAt[1]) < 4;
    const hit = click && this.mentionAtPoint(ev, doc);
    setTimeout(() => {
      const r = selectionRange(doc);
      if (r) {
        this.selection = { doc: this.info.doc, layer: this.layer, select: { char: r } };
        changed();
      } else if (hit) this.selectMention(hit, doc);
      else if (click) { const h = this.highlightAt(ev, doc); if (h && h !== this.hlCur) this.goHighlight(h, false); }
    }, 0);
  }
  clearSelection() {
    this.selection = null;
    (this.frame?.contentDocument || document).getSelection()?.removeAllRanges();
    document.getSelection().removeAllRanges();
    this.body.querySelectorAll(".region").forEach((r) => r.remove());
    if (this.grid) { this.grid.anchor = this.grid.focus = null; this.paintCells(); }
    if (this.hex) { this.hex.anchor = this.hex.focus = null; this.paintHex(); }
    changed();
  }

  // where the locator is, scrolled into view
  async scrollTo(loc) {
    const sel = loc.select || {};
    if (this.mode === "grid") return this.scrollToCells(sel);
    if (this.mode === "hex") return sel.bytes && this.scrollToByte(sel.bytes[0]);
    if (this.mode === "page") {
      let n = Array.isArray(sel.page) ? sel.page[0] : sel.page;
      if (sel.char) {
        const g = this.boxesFor(...sel.char)[0];
        if (g) {
          const p = this.pageEls[g.page - 1];
          this.body.scrollTop = p.offsetTop + g.box[1] * p.clientHeight - this.body.clientHeight / 3;
          return;
        }
        const t = await layerText(this.layer);
        n = t.cps.slice(0, sel.char[0]).filter((c) => c === "\f").length + 1;
      }
      if (n && this.pageEls[n - 1]) this.body.scrollTop = this.pageTop(this.pageEls[n - 1]) - 8;
    } else if (sel.char) {
      const root = this.textRoot();
      const rect = root && rangeRects(root, sel.char[0], sel.char[0] + 1)[0];
      if (!rect) return;
      if (this.mode === "flow") this.frame.contentWindow.scrollBy(0, rect.top - 120);
      else this.body.scrollTop += rect.top - this.body.getBoundingClientRect().top - 120;
    }
  }
  flash(loc) {
    const sel = parseLoc(loc).select || {};
    const h = { loc: locString(loc), label: "opened", range: sel.char, bytes: sel.bytes, region: sel.xywh && { page: sel.page, xywh: sel.xywh }, cells: sel.cells && { sheet: sel.sheet, cells: sel.cells }, temp: true };
    this.highlights.push(h);
    this.drawBoxes();
    setTimeout(() => { this.highlights = this.highlights.filter((x) => x !== h); this.drawBoxes(); }, 1800);
  }
  async highlight(loc, label) {
    const l = parseLoc(loc);
    if (l.doc !== this.info?.doc || (l.layer && l.layer !== this.layer)) await this.open(l, { quiet: true });
    const sel = l.select || {}, at = locString(l);
    // the same place again (say, a note clicked twice) takes the newer label, not a second highlight
    const same = this.highlights.find((h) => !h.temp && h.loc === at);
    if (same) { if (label) same.label = label; }
    else this.highlights.push({ loc: at, label, range: sel.char, bytes: sel.bytes, region: sel.xywh && { page: sel.page, xywh: sel.xywh },
                                cells: sel.cells && { sheet: sel.sheet, cells: sel.cells } });
    this.drawBoxes();
    this.renderHighlights();
    await this.scrollTo(l);
  }
  clearHighlights() {
    this.highlights = []; this.hlCur = null;
    this.drawBoxes();
    this.renderHighlights();
  }
  hlClass(h) { return h === this.hlCur ? "hl hlcur" : "hl"; }
  // the highlights (not an open's brief flash) in the order they come in the document
  hlList() {
    const key = (h) => {
      if (h.range) return h.range[0];
      if (h.bytes) return h.bytes[0];
      if (h.region) return h.region.page * 1e6 + h.region.xywh[1] * 1e5;
      const c = h.cells && parseCells(h.cells.cells);
      return c ? c.r0 * 1e4 + c.c0 : 0;
    };
    return this.highlights.filter((h) => !h.temp).map((h, i) => [key(h), i, h])
      .sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((x) => x[2]);
  }
  // ]/[ with no sequence, and the bar's buttons: the next or previous highlight
  async stepHighlight(delta) {
    const hs = this.hlList();
    if (!hs.length) return toast("Nothing to step through here: no sequence and no highlights");
    const i = hs.indexOf(this.hlCur);
    const next = i < 0 ? (delta > 0 ? 0 : hs.length - 1) : i + delta;
    if (next < 0 || next >= hs.length) return toast(delta > 0 ? "That was the last highlight" : "That was the first highlight");
    await this.goHighlight(hs[next]);
  }
  async goHighlight(h, scroll = true) {
    this.hlCur = h;
    const l = parseLoc(h.loc);
    if (l.layer && l.layer !== this.layer) await this.open({ doc: l.doc, layer: l.layer }, { quiet: true });
    this.drawBoxes();
    this.renderHighlights();
    if (scroll) await this.scrollTo(l);
    changed();
  }
  // the highlight at a mouse event, if the pointer is on one (text in any mode but grid and hex)
  highlightAt(ev, doc) {
    const hs = this.hlList().filter((h) => h.range);
    if (!hs.length) return null;
    const w = ev.target?.closest?.(".w");
    let s = null;
    if (w) s = Number(w.dataset.s);
    else {
      const r = doc.caretRangeFromPoint?.(ev.clientX, ev.clientY);
      if (r) s = offsetOf(r.startContainer, r.startOffset);
    }
    if (s === null || Number.isNaN(s)) return null;
    const under = hs.filter((h) => h.range[0] <= s && s < h.range[1]);
    // the innermost, when highlights nest
    return under.sort((a, b) => (a.range[1] - a.range[0]) - (b.range[1] - b.range[0]))[0] || null;
  }
  renderHighlights() { this.renderNav(); this.renderAnnotations(); }
  // the bar at the top of the pane: buttons to step through the sequence and the highlights, and the
  // current highlight's label, so neither depends on knowing the ] and [ keys
  renderNav() {
    const s = this.sequence, hs = this.hlList(), parts = [];
    const btn = (text, title, fn) => el("button", { title, onclick: (ev) => { ev.stopPropagation(); fn(); } }, text);
    if (s) parts.push(el("span", { class: "nav-group" },
      el("span", { class: "nav-kind" }, "Sequence"),
      btn("‹ Prev", "Previous in the sequence · shortcut: [", () => this.step(-1)),
      el("span", { class: "nav-pos" }, `${s.position + 1} of ${s.items.length}`),
      btn("Next ›", "Next in the sequence · shortcut: ]", () => this.step(1))));
    if (hs.length) {
      const i = hs.indexOf(this.hlCur), key = (k) => s ? "" : ` · shortcut: ${k}`;
      const label = i < 0 ? "" : hs[i].label || "";
      parts.push(el("span", { class: "nav-group" },
        el("span", { class: "nav-kind" }, "Highlights"),
        btn("‹ Prev", "Previous highlight" + key("["), () => this.stepHighlight(-1)),
        el("span", { class: "nav-pos" }, `${i < 0 ? "–" : i + 1} of ${hs.length}`),
        btn("Next ›", "Next highlight" + key("]"), () => this.stepHighlight(1)),
        i < 0 ? el("span", { class: "nav-hint" }, `Next goes to the first`)
              : el("span", { class: "nav-label", title: label }, label)));
    }
    this.nav.replaceChildren(...parts);
    this.nav.hidden = !parts.length;
  }

  onScroll() {
    if (this.mode === "hex" && this.hex) requestAnimationFrame(() => this.drawHex());
    if (entityCard.pane === this) entityCard.hide();
    clearTimeout(this.scrollTimer);
    this.scrollTimer = setTimeout(() => { this.updateStatus(); changed(); }, 150);
  }
  updateStatus() {
    const st = $(".status", this.head);
    if (!st) return;
    let text = "";
    if (this.mode === "page" && this.pageEls) {
      const top = this.body.scrollTop, bottom = top + this.body.clientHeight;
      const vis = this.pageEls.filter((p) => { const c = p.parentElement; return c.offsetTop < bottom && c.offsetTop + c.offsetHeight > top; })
        .map((p) => Number(p.dataset.page));
      if (vis.length) {
        this.visible = { page: [vis[0], vis[vis.length - 1]] };
        const n = vis[0], label = this.info.page_labels?.[n];
        text = `page ${n} of ${this.pageEls.length}` + (label && label !== String(n) ? ` (p. ${label})` : "");
        const bates = this.batesFor(n);
        if (bates) text += " · " + bates;
        const ex = this.exhibitFor(n);
        if (ex) text += " · " + ex;
      }
    } else if (this.mode === "grid" && this.grid) {
      text = this.gridStatus();
    } else if (this.mode === "hex" && this.hex) {
      text = this.hexStatus();
    } else if (this.mode === "text") {
      const spans = [...this.body.querySelectorAll("[data-s]")];
      const top = this.body.getBoundingClientRect().top, bottom = top + this.body.clientHeight;
      const vis = spans.filter((s) => { const r = s.getBoundingClientRect(); return r.bottom > top && r.top < bottom; });
      if (vis.length) this.visible = { char: [Number(vis[0].dataset.s), Number(vis[vis.length - 1].dataset.s) + cpLen(vis[vis.length - 1].textContent)] };
    }
    const custodian = (this.info?.custodian || "").replace("cust:", "");
    if (custodian) text = custodian + (text ? " · " + text : "");
    if (this.sequence) text += ` · ${this.sequence.position + 1}/${this.sequence.items.length}`;
    st.textContent = text;
    this.markOutline();
  }

  // -- reading it with an agent (#135, docread.py): its outline, and a search in plain English --------
  // The outline is kept (by the text), so it shows when the document opens again; a question's answers
  // are highlights, labelled with why each answers, best first.
  outline() { return OUTLINES.get(this.layer) || this.currentLayer()?.outline || null; }
  outlining() { const r = READING.get(readKey(this.info?.doc, "outline")); return !!r && working(r) && r.layer === this.layer; }
  long() { return (this.info?.pages?.length || 0) >= 6 || (this.textLen?.layer === this.layer && this.textLen.n >= 12000); }
  makeOutline(again = false) {
    const key = readKey(this.info.doc, "outline");
    if (READING.get(key) && working(READING.get(key))) return;
    READING.set(key, { key, pane: this.id, task: "outline", layer: this.layer, state: "starting" });
    post({ type: "worker-start", pane: this.id, task: "outline", doc: this.info.doc, layer: this.layer, again });
    this.renderAnnotations();
  }
  askBox() {
    const box = el("input", { class: "docask", type: "search", placeholder: "Ask this document…", value: this.asked?.query || "",
      title: "Find passages by what they say, in plain English: an agent reads the document and highlights what answers (/)",
      onkeydown: (ev) => {
        if (ev.key === "Enter" && box.value.trim()) { ev.preventDefault(); this.ask(box.value.trim()); }
        else if (ev.key === "Escape") { ev.stopPropagation(); box.blur(); this.body.focus(); }
      } });
    return box;
  }
  ask(query) {
    if (!this.info) return;
    const n = ++adhoc.askCount;
    const key = readKey(this.info.doc, "find", n);
    if (this.asked && working(this.asked)) post({ type: "worker-stop", pane: this.id, key: this.asked.key });
    this.asked = { key, pane: this.id, task: "find", query, layer: this.layer, doc: this.info.doc, state: "starting" };
    READING.set(key, this.asked);
    post({ type: "worker-start", pane: this.id, task: "find", doc: this.info.doc, layer: this.layer, query, n });
    this.renderAnnotations();
  }
  clearAsked() {
    if (this.asked && working(this.asked)) post({ type: "worker-stop", pane: this.id, key: this.asked.key });
    this.asked = null;
    this.highlights = this.highlights.filter((h) => !h.asked);
    if (this.hlCur?.asked) this.hlCur = null;
    const box = $(".docask", this.head); if (box) box.value = "";
    this.drawBoxes(); this.renderHighlights();
  }
  // a question's answers came: the last question's highlights give way to these, and the best is shown
  answered(r) {
    this.highlights = this.highlights.filter((h) => !h.asked);
    if (this.hlCur?.asked) this.hlCur = null;
    const loc = (x) => locString({ doc: r.doc, layer: r.layer, select: { char: [x.start, x.end] } });
    const hs = (r.results || []).map((x, i) => ({ loc: loc(x), label: `${i + 1}. ${x.why}`, range: [x.start, x.end], asked: true, rank: i }));
    this.highlights.push(...hs);
    this.drawBoxes();
    if (hs.length && r.layer === this.layer) this.goHighlight(hs[0]);
    else this.renderHighlights();
  }
  askedSide() {
    const a = this.asked;
    if (!a || a.doc !== this.info?.doc) return [];
    const n = this.highlights.filter((h) => h.asked).length;
    const line = working(a) ? (a.state === "queued" ? "waiting for a free agent…" : "an agent is reading it…")
      : a.state === "failed" ? "the agent couldn't: " + (a.error || "it stopped")
      : n ? `${plural(n, "passage")}, best first: ] and [ step through them` : (a.note || "nothing in it answers that");
    return [el("div", { class: "side-h" }, "Asked", el("a", { class: "side-act", title: "Clear the question and its highlights", onclick: () => this.clearAsked() }, "clear")),
      el("div", { class: "ann asked" + (working(a) ? " busy" : "") }, el("div", {}, a.query), el("div", { class: "who" }, line),
        ...(!working(a) && n && a.note ? [el("div", { class: "who" }, a.note)] : []))];
  }
  outlineSide() {
    const o = this.outline(), busy = this.outlining();
    if (!o && !busy && !this.long()) return [];
    const head = el("div", { class: "side-h outline-h" }, "Outline",
      ...(o && !busy ? [el("a", { class: "side-act", title: "Collapse or expand the outline", onclick: () => { prefSet("adhoc.outline.shut", prefGet("adhoc.outline.shut", "") ? "" : "1"); this.renderAnnotations(); } },
                              prefGet("adhoc.outline.shut", "") ? "show" : "hide"),
                       el("a", { class: "side-act", title: `Made by an agent${o.at ? ", " + shortDate(o.at) : ""}. Make it again`, onclick: () => this.makeOutline(true) }, "redo")] : []));
    if (busy) return [head, el("div", { class: "ann outline-busy busy" }, el("div", {}, "An agent is reading the document for its outline…"))];
    if (!o) return [head, el("div", { class: "ann outline-offer", title: "An agent reads the document and lists its parts, so you can jump to them. It is kept for next time.",
      onclick: () => this.makeOutline() }, el("div", {}, "Let an agent outline it"), el("div", { class: "who" }, "its parts, to jump to"))];
    if (prefGet("adhoc.outline.shut", "")) return [head];
    if (!o.entries.length) return [head, el("div", { class: "who" }, "The agent found no parts in it.")];
    this.outlineRows = o.entries.map((e) => el("div", { class: `outline-row lv${e.level}` + (e.own ? "" : " theirs"),
      title: (e.own ? e.title : `${e.title}\n(the agent's label: the document has no heading here)`) + (e.page ? ` · p. ${e.page}` : ""),
      onclick: () => { const l = { doc: this.info.doc, layer: this.layer, select: { char: [e.start, e.end] } }; this.flash(l); this.scrollTo(l); } },
      el("span", { class: "ot" }, e.title), e.page && this.info.pages ? el("span", { class: "op" }, String(e.page)) : ""));
    const box = el("div", { class: "outline" }, ...this.outlineRows);
    queueMicrotask(() => this.markOutline());
    return [head, box];
  }
  // passages of this document an agent checked (worker.py: Otherwise): does anything say otherwise?
  checksSide() {
    const doc = this.info?.doc;
    if (!doc) return [];
    const kept = this.info.checks || [], fresh = CHECKED.get(doc) || [];
    // a check dug deeper comes back with the same id: the fresh one replaces the one kept
    const all = [...kept.filter((k) => !fresh.some((c) => c.check === k.check)), ...fresh];
    const digging = new Map([...CHECKING.values()].filter((c) => c.doc === doc && c.deeper).map((c) => [c.deeper, c]));
    const busy = [...CHECKING.values()].filter((c) => c.doc === doc && !c.deeper);
    if (!all.length && !busy.length) return [];
    const go = (c) => this.highlight({ doc, layer: c.layer || this.layer, select: { char: c.select?.char || c.chars } }, "the passage checked");
    const quote = (c) => el("div", { class: "check-passage", title: "Go to the passage", onclick: () => go(c) },
      "“" + clip((c.passage || "").replace(/\s+/g, " ").trim(), 160) + "”");
    const LABEL = { disagrees: "Says otherwise", agrees: "Agrees", adds: "Adds" };
    const kids = [el("div", { class: "side-h", title: "Passages an agent checked against the rest of the matter" }, "Does anything say otherwise?")];
    for (const c of busy) kids.push(el("div", { class: "ann check busy" + (c.state === "failed" ? " failed" : "") }, quote(c),
      el("div", { class: "who" }, c.state === "failed" ? "the agent couldn't: " + (c.error || "it stopped")
        : c.state === "queued" ? "waiting for a free agent…" : "an agent is checking it: " + (c.text || "starting")),
      ...(working(c) ? [el("a", { class: "check-stop", onclick: () => post({ type: "worker-stop", pane: this.id, key: c.key }) }, "stop")] : [])));
    for (const c of all.slice().reverse()) {
      const parts = [quote(c), el("div", { class: "check-sum" }, c.summary || (c.state === "stopped" ? "Stopped before it answered." : "No answer."))];
      // how far it looked, under its answer: where the user decides whether to dig deeper
      parts.push(lookedHowFar(c));
      const dig = digging.get(c.check);
      if (dig) parts.push(el("div", { class: "who check-digging" }, dig.state === "failed" ? "couldn't dig deeper: " + (dig.error || "it stopped")
          : dig.state === "queued" ? "waiting for a free agent to dig deeper…" : "digging deeper: " + (dig.text || "starting"),
        ...(working(dig) ? [" · ", el("a", { class: "check-stop", onclick: () => post({ type: "worker-stop", pane: this.id, key: dig.key }) }, "stop")] : [])));
      else if (c.select?.char) parts.push(el("button", { class: "check-deeper", title: "Another agent picks up where this one stopped: other searches, the documents it didn't read. It adds what it finds here.",
        onclick: () => startCheck(this, c.passage, c) }, (c.rounds || 1) > 1 ? "Dig deeper again" : "Dig deeper"));
      for (const st of ["disagrees", "agrees", "adds"]) {
        const fs = (c.finds || []).filter((f) => f.stance === st);
        if (!fs.length) continue;
        parts.push(el("div", { class: "check-h " + st }, `${LABEL[st]} · ${fs.length}`));
        for (const f of fs) parts.push(el("div", { class: "check-find " + st + ((c.rounds || 1) > 1 && f.round === c.rounds ? " new" : ""),
          title: "Open it beside, at the place that shows this", onclick: () => openFromPane(this, locString(f.loc), true) },
          el("div", {}, f.how || ""), el("div", { class: "who" }, [f.title, f.date].filter(Boolean).join(" · ") + (f.quotes_it ? " · quotes the passage" : ""))));
      }
      parts.push(el("div", { class: "who" }, `an agent${c.at ? ", " + shortDate(c.at) : ""} · its words, not the documents'`));
      kids.push(el("div", { class: "ann check" + (dig && working(dig) ? " busy" : "") }, ...parts));
    }
    return kids;
  }
  // the part of the outline being read now, marked as the pane scrolls
  markOutline() {
    const o = this.outline(), rows = this.outlineRows;
    if (!o || !rows || !rows[0]?.isConnected || rows.length !== o.entries.length) return;
    const v = this.visible || {};
    let i = -1;
    if (v.page) i = o.entries.findLastIndex((e) => (e.page || 1) <= v.page[0]);
    else if (v.char) i = o.entries.findLastIndex((e) => e.start <= v.char[0] + 40);
    rows.forEach((r, j) => r.classList.toggle("current", j === i));
    if (i >= 0 && rows[i].classList.contains("current")) {
      const box = rows[i].parentElement, top = rows[i].offsetTop - box.offsetTop;
      if (top < box.scrollTop || top > box.scrollTop + box.clientHeight - 20) box.scrollTop = top - box.clientHeight / 3;
    }
  }

  batesFor(page) {
    for (const r of [...(this.info?.bates || [])].reverse()) {
      if (!r.page_map) return page === 1 ? r.begin : null;
      const i = r.page_map.indexOf(page);
      if (i >= 0) {
        const m = /^(.*?)(\d+)$/.exec(r.begin);
        return m[1] + String(Number(m[2]) + i).padStart(m[2].length, "0");
      }
    }
    // else the number it was produced to us under (a native has one, for its first page)
    const p = this.info?.meta?.produced;
    if (p) return p.pages ? p.pages[page - 1] ?? null : page === 1 ? p.begin : null;
    return null;
  }
  // the latest exhibit with this page in it, and the page's number in the exhibit
  exhibitFor(page) {
    for (const x of [...(this.info?.exhibits || [])].reverse()) {
      if (!x.page_map) return x.label;
      const i = x.page_map.indexOf(page);
      if (i >= 0) return `${x.label}, p. ${i + 1}`;
    }
    return null;
  }
  async step(delta) {
    if (!this.sequence) return this.stepHighlight(delta);
    const s = this.sequence;
    const next = s.position + delta;
    if (next < 0 || next >= s.items.length) return toast(delta > 0 ? "End of the sequence" : "Start of the sequence");
    s.position = next;
    await this.open(s.items[next], { source: "user" });
    if (s.from) callPane(s.from, "follow", s.items[next]);
    for (const d of s.items.slice(next + 1, next + 4)) docInfo(parseLoc(d).doc).catch(() => {});
    prefetch(s.items.slice(next + 1, next + 4));
    changed();
  }
  // a linked list pane's choice: its sequence, at this item
  seqOpen(sequence, loc) {
    this.sequence = sequence;
    const i = (sequence?.items || []).indexOf(loc);
    if (i >= 0) prefetch(sequence.items.slice(i + 1, i + 4));
    return this.open(loc, { source: "pane" });
  }
  page(delta) {
    if (this.mode === "flow") this.frame.contentWindow.scrollBy(0, delta * this.frame.clientHeight * 0.9);
    else this.body.scrollBy(0, delta * this.body.clientHeight * 0.9);
  }

  renderAnnotations() {
    if (!this.info) return;
    const doc = this.info.doc, A = adhoc.annotations;
    const color = (t) => A.definitions.find((d) => d.tag === t)?.color || "var(--muted)";
    const docTags = A.tags.filter((t) => t.target.doc === doc && !t.target.select);
    $(".chips", this.head)?.replaceChildren(...docTags.map((t) => t.carried
      ? el("span", { class: "chip carried " + (t.by === "claude" ? "by-claude" : ""), style: `color:${color(t.tag)}`,
          title: carriedNote(t.carried) + "\nClick to confirm it still holds.",
          onclick: () => confirmCarried({ tag: t.tag, target: t.target }, `“${t.tag}”`) }, "↪ " + t.tag)
      : el("span", { class: "chip " + (t.by === "claude" ? "by-claude" : ""), style: `color:${color(t.tag)}`, title: `${t.by}, ${t.at}` }, t.tag)),
      ...bundlesOf(doc).flatMap((b) => A.tags.filter((t) => t.target.bundle === b.bundle).map((t) =>
        el("span", { class: "chip via-bundle " + (t.by === "claude" ? "by-claude" : ""), style: `color:${color(t.tag)}`,
          title: `On the bundle “${b.name}”, which this document is in (${t.by}, ${t.at})` }, "◫ " + t.tag))));
    const allRanged = A.tags.filter((t) => t.target.doc === doc && t.target.select);
    const ranged = allRanged.filter((t) => inFacet("tag", t.tag));
    const allNotes = A.notes.filter((n) => n.target?.doc === doc);
    const notes = allNotes.filter((n) => inFacet("note", n.note));
    const item = (cls, text, who, target, extra = []) => el("div", { class: "ann " + cls + (who === "claude" ? " by-claude" : ""),
      onclick: () => target?.select && this.highlight(target, "annotation") }, el("div", {}, text), el("div", { class: "who" }, who), ...extra);
    // a carried-over tag or note: marked, with where it came from and a way to confirm it
    const carriedBits = (c, what, req) => c ? [el("div", { class: "carried-note", title: carriedNote(c) },
      "↪ carried over" + (c.unplaced ? " (its passage isn't in this version)" : "") + ": may not reflect what changed. ",
      el("a", { onclick: (e) => { e.stopPropagation(); confirmCarried(req, what); } }, "confirm"))] : [];
    const kids = [...this.askedSide(), ...this.checksSide(), ...this.outlineSide()];
    // the highlights, labelled, in document order: click one to go to it
    const hs = this.hlList();
    if (hs.length) kids.push(el("div", { class: "side-h" }, "Highlights"));
    hs.forEach((h, i) => kids.push(el("div", { class: "ann hl-item" + (h === this.hlCur ? " current" : ""), title: "Go to this highlight",
      onclick: () => this.goHighlight(h) }, el("div", {}, h.label || "(no label)"), el("div", { class: "who" }, `highlight ${i + 1} of ${hs.length}`))));
    if (ranged.length) kids.push(el("div", { class: "side-h" }, "Tags"));
    for (const t of ranged) kids.push(item(t.carried ? "carried" : "", `▍${t.tag}: “${(t.target.quote?.exact || "").slice(0, 60)}”`, t.by, t.target,
      carriedBits(t.carried, `“${t.tag}”`, { tag: t.tag, target: t.target })));
    const top = notes.filter((n) => !n.parent || !notes.some((p) => p.note === n.parent));
    const thread = (n, depth) => {
      const mine = n.by === adhoc.user;
      kids.push(item((depth ? "reply" : "") + (n.carried ? " carried" : ""), n.body, n.by + (n.edited_at ? " (edited)" : ""), n.target, [
        ...carriedBits(n.carried, "this note", { note: n.note }),
        el("a", { onclick: (e) => { e.stopPropagation(); noteEditor({ op: "reply", parent: n.note }, "Reply"); } }, "reply "),
        ...(mine || true ? [el("a", { onclick: (e) => { e.stopPropagation(); noteEditor({ op: "edit-note", note: n.note }, "Edit note", n.body); } }, "edit "),
          el("a", { onclick: (e) => { e.stopPropagation(); if (confirm("Delete this note?")) annotate({ op: "delete-note", note: n.note }); } }, "delete")] : []),
      ]));
      for (const r of notes.filter((x) => x.parent === n.note)) thread(r, depth + 1);
    };
    if (top.length) kids.push(el("div", { class: "side-h" }, "Notes"));
    top.forEach((n) => thread(n, 0));
    // the bundles this document (or part of it) is in: each with its tags and notes, which are on the bundle as a whole
    const bundles = bundlesOf(doc);
    const shownBundles = bundles.filter((b) => inFacet("bundle", b.bundle));
    if (shownBundles.length) kids.push(el("div", { class: "side-h", title: "Bundles: documents, or parts of them, treated as one. Tags and notes here are on the whole bundle." }, "In bundles"));
    const splitsShown = new Set();
    for (const b of shownBundles) {
      const mine = b.parts.filter((p) => p.doc === doc);
      // a split's pieces come under one heading, with a way to list them all
      if (b.split && !splitsShown.has(b.split.name)) {
        splitsShown.add(b.split.name);
        kids.push(el("div", { class: "split-h", title: "A way of dividing this document into pieces (meta split). There can be several." },
          `Split “${b.split.name}” · ${b.split.pieces} pieces · `,
          el("a", { title: "Every piece, a row each, in a list pane: pick one to go to it",
            onclick: () => metaPane(["doc:" + (b.split.of || doc), "--splits", b.split.name], this) }, "list them")));
      }
      const others = [...new Set(b.parts.map((p) => p.doc).filter((d) => d !== doc))];
      const btags = A.tags.filter((t) => t.target.bundle === b.bundle).map((t) => t.tag);
      // a piece of a split of this document (split.py) is named without the document's name, and is pages, not passages
      const paged = mine.length && mine.every((p) => p.select?.page !== undefined && p.select.char === undefined);
      const piece = paged && b.split;
      const pagesOf = (p) => Array.isArray(p.select.page) ? `pp. ${p.select.page[0]}–${p.select.page[1]}` : `p. ${p.select.page}`;
      const made = b.split ? `\nPiece ${b.split.piece} of ${b.split.pieces} of the split “${b.split.name}”` : b.from ? `\nMade from ${b.from}` : "";
      kids.push(el("div", { class: "ann bundle" + (b.by === "claude" ? " by-claude" : ""), title: (b.summary || b.name) + made,
        onclick: () => { const r = mine.find((p) => p.select); if (!r) return;
                         if (paged) this.scrollTo(parseLoc(locString(r))); else this.highlight(r, `In the bundle “${b.name}”`); } },
        el("div", {}, "◫ " + (piece ? b.name.split(" · ").slice(1).join(" · ") || b.name : b.name) + (btags.length ? " · " + btags.join(", ") : "")),
        el("div", { class: "who" }, (paged ? mine.map(pagesOf).join(", ")
                                     : mine.some((p) => !p.select) ? "this document" : plural(mine.length, "passage") + " here")
          + (others.length ? ` and ${plural(others.length, "other document")}` : "") + " · " + b.by),
        ...(others.length ? [el("div", { class: "bundle-parts" }, ...others.slice(0, 8).map((d, i) =>
          el("a", { title: "Open this part", onclick: (e) => { e.stopPropagation(); this.open(b.parts.find((p) => p.doc === d).select
            ? locString(b.parts.find((p) => p.doc === d)) : "doc:" + d, { source: "pane" }); } }, `part ${i + 1} `)),
          ...(others.length > 8 ? [el("span", {}, `+${others.length - 8} more`)] : []))] : []),
        el("span", { class: "bundle-acts" },
          // a split's pieces are listed together, from the heading above them
          ...(piece ? [] : [el("a", { title: "Its parts in a list pane, with a preview",
            onclick: (e) => { e.stopPropagation(); metaPane(["bundle:" + b.bundle], this); } }, "list parts"), " · "]),
          el("a", { onclick: (e) => { e.stopPropagation(); noteEditor({ op: "note", target: { bundle: b.bundle } }, `Note on the bundle “${b.name}”`); } }, "note on the bundle"))));
      const bnotes = A.notes.filter((n) => n.target?.bundle === b.bundle && inFacet("note", n.note));
      const btop = bnotes.filter((n) => !n.parent || !bnotes.some((p) => p.note === n.parent));
      const bthread = (n, depth) => {
        kids.push(item("bundle-note " + (depth ? "reply" : ""), n.body, n.by + (n.edited_at ? " (edited)" : ""), null, [
          el("a", { onclick: (e) => { e.stopPropagation(); noteEditor({ op: "reply", parent: n.note }, "Reply"); } }, "reply "),
          el("a", { onclick: (e) => { e.stopPropagation(); noteEditor({ op: "edit-note", note: n.note }, "Edit note", n.body); } }, "edit "),
          el("a", { onclick: (e) => { e.stopPropagation(); if (confirm("Delete this note?")) annotate({ op: "delete-note", note: n.note }); } }, "delete")]));
        for (const r of bnotes.filter((x) => x.parent === n.note)) bthread(r, depth + 1);
      };
      btop.forEach((n) => bthread(n, 0));
    }
    // the facts that rest on this document: links and entities whose evidence is here
    const here = (see) => (see || []).filter((t) => t.doc === doc);
    const facts = [];
    for (const l of A.links || []) if (here(l.see).length && inFacet("link", l.link)) facts.push({ text: linkSentence(l), by: l.by, at: here(l.see)[0], link: l });
    for (const e of A.entities || []) if (here(e.see).length && inFacet("entity", e.entity)) facts.push({ text: `${e.name} (${ENTITY_KIND[e.kind] || e.kind})`, by: e.by, at: here(e.see)[0], entity: e });
    if (facts.length) kids.push(el("div", { class: "side-h", title: "Links and entities whose evidence is in this document" }, "Evidence for"));
    for (const f of facts) kids.push(el("div", { class: "ann fact" + (f.by === "claude" ? " by-claude" : ""), title: f.at.select ? "Go to the evidence" : "",
      onclick: () => f.at.select && this.highlight(f.at, f.text) }, el("div", {}, f.text), el("div", { class: "who" }, f.link ? "link" + (f.link.date ? " · " + f.link.date : "") : "entity")));
    const hidden = (allRanged.length - ranged.length) + (allNotes.length - notes.length) + (bundles.length - shownBundles.length);
    if (adhoc.facet && hidden) kids.push(el("div", { class: "side-more" }, `${plural(hidden, "tag or note", "tags and notes")} on other issues · `,
      el("a", { onclick: () => setFacet(null) }, "show all")));
    this.side.replaceChildren(...kids);
  }

  // -- the entity layer: known entities' mentions, and suggestions from the entities index --

  async loadEntities() {
    const layer = this.currentLayer();
    if (!layer || this.mode === "grid") { this.ents = null; this.updateEntityStat(); return; }
    const id = layer.id;
    const [t, det, dts] = await Promise.all([layerText(id), detected(id), layerDates(id)]);
    if (this.layer !== id) return;
    refreshCandidates();
    const folded = cache.folded[id] ??= entityFoldText(t.cps);
    const ents = adhoc.annotations.entities || [];
    const known = findEntityMentions(t.cps, ents, folded).map((x) => ({ ...x, known: true }));
    const suggested = det.filter((d) => !known.some((k) => d.start < k.end && k.start < d.end));
    // dates: placed by the document's own date; a known entity's name wins over a date inside it
    const anchor = this.info?.dated?.date;
    const dates = dts.map((d) => ({ ...d, isDate: true, resolved: resolveDate(d, anchor), until: resolveUntil(d, anchor) }))
      .filter((d) => d.resolved && !known.some((k) => d.start < k.end && k.start < d.end));
    this.ents = { layer: id, cps: t.cps, known, suggested, dates };
    this.updateEntityStat();
    this.drawBoxes();
    changed();
  }
  shownEntities() {
    if (!this.ents || this.ents.layer !== this.layer || adhoc.entityMode === "off") return [];
    return [...(adhoc.entityMode === "all" ? [...this.ents.known, ...this.ents.suggested] : this.ents.known), ...this.ents.dates];
  }
  updateEntityStat() {
    const b = $(".entstat", this.head);
    if (!b) return;
    b.hidden = !this.ents || (!this.ents.known.length && !this.ents.suggested.length && !this.ents.dates.length);
    if (!this.ents) return;
    const k = new Set(this.ents.known.flatMap((x) => x.entities)).size, s = new Set(this.ents.suggested.map((x) => x.key)).size;
    const d = this.ents.dates.length;
    b.textContent = adhoc.entityMode === "off" ? "entities and dates hidden" : `${k} known` + (s ? ` · ${s} suggested` + (adhoc.entityMode === "known" ? " (hidden)" : "") : "")
      + (d ? ` · ${plural(d, "date")}` : "");
    b.className = "entstat " + adhoc.entityMode;
  }
  // the mention under a mouse event, if the pointer is on its words
  mentionAtPoint(ev, doc) {
    const shown = this.shownEntities();
    if (!shown.length) return null;
    let s = null;
    const w = ev.target?.closest?.(".w");
    if (w) s = Number(w.dataset.s);
    else {
      const r = doc.caretRangeFromPoint?.(ev.clientX, ev.clientY);
      if (r) s = offsetOf(r.startContainer, r.startOffset);
    }
    if (s === null || Number.isNaN(s)) return null;
    const cands = shown.filter((x) => x.start <= s + (w ? cpLen(w.textContent) - 1 : 0) && s <= x.end);
    for (const x of cands) {
      if (w) { if (x.start < s + cpLen(w.textContent) && s < x.end) return x; continue; }
      const root = this.textRoot();
      if (root && rangeRects(root, x.start, x.end).some((rc) => ev.clientX >= rc.left - 1 && ev.clientX <= rc.right + 1 && ev.clientY >= rc.top - 1 && ev.clientY <= rc.bottom + 1)) return x;
    }
    return null;
  }
  watchHover(doc, target, frame = null) {
    target.addEventListener("mousedown", (ev) => { this.downAt = [ev.clientX, ev.clientY]; });
    let pending = false;
    target.addEventListener("mousemove", (ev) => {
      if (pending || ev.buttons) return;
      pending = true;
      requestAnimationFrame(() => {
        pending = false;
        const x = this.mentionAtPoint(ev, doc);
        if (x) entityCard.hoverOn(this, x, ev, frame);
        else entityCard.hoverOff();
        const h = !x && this.highlightAt(ev, doc);
        const tip = h ? (h.label || "Highlighted") : "";
        if (target.title !== tip) target.title = tip;
      });
    });
    target.addEventListener("mouseleave", () => entityCard.hoverOff());
  }
  selectMention(x, doc) {
    const root = this.mode === "page" ? this.body : this.textRoot();
    const a = root && pointAt(root, x.start), b = root && pointAt(root, x.end);
    if (a && b) {
      const r = (root.ownerDocument || doc).createRange();
      r.setStart(...a); r.setEnd(...b);
      const sel = (root.ownerDocument || doc).getSelection();
      sel.removeAllRanges(); sel.addRange(r);
    }
    this.selection = { doc: this.info.doc, layer: this.layer, select: { char: [x.start, x.end] } };
    entityCard.hide();
    const name = x.known ? entityById(x.entities[0])?.name : x.form.replace(/\s+/g, " ");
    toast(`Selected ${name}: ask your agent about it` + (x.known ? "" : x.isDate ? " (\"what else happened then?\")" : ", or press e to add it to the entities"));
    changed();
  }
  // the entity the selection is (or is inside of): what Claude sees as "this"
  selectionMention() {
    const c = this.selection?.select?.char;
    if (!c || !this.ents || this.selection.layer !== this.ents.layer) return null;
    const all = [...this.ents.known, ...this.ents.suggested, ...this.ents.dates];
    return all.find((x) => x.start === c[0] && x.end === c[1]) || all.find((x) => x.start <= c[0] && c[1] <= x.end) || null;
  }
  // the date the selection is (or is inside of), resolved
  selectionDate() {
    const c = this.selection?.select?.char;
    if (!c || !this.ents || this.selection.layer !== this.ents.layer) return null;
    const x = this.ents.dates.find((d) => d.start <= c[0] && c[1] <= d.end);
    if (!x) return null;
    return { form: x.form.replace(/\s+/g, " "), date: x.resolved, kind: x.kind, ...(x.until ? { until: x.until } : {}),
             ...(x.ambiguous ? { ambiguous: true, alt: x.alt, read: x.read || "month first", ...(x.basis ? { basis: x.basis } : {}) } : {}),
             ...(x.header ? { quoted_from: x.header.who } : {}) };
  }
  selectionEntity() {
    const x = this.selectionMention();
    if (!x || x.isDate) return null;
    if (x.known) return { known: x.entities.map((id) => { const e = entityById(id); return e && { entity: id, name: e.name, kind: e.kind, summary: e.summary }; }).filter(Boolean) };
    const { start, end, ...d } = x;
    const c = adhoc.candidates[d.key];
    return { suggested: { ...d, ...(c && d.kind !== "term" ? { docs: c.docs } : {}) } };
  }

  // the date strip: when the document was sent (or attached, created,
  // modified), and where that date came from; hover the date for its card
  renderStrip() {
    const d = this.info?.dated || {};
    const parts = [];
    if (d.date) {
      this.stripMention = { isDate: true, strip: true, kind: "absolute", form: d.date, resolved: d.date.slice(0, 10), source: d.source };
      const date = el("span", { class: "pd-date" }, fmtDateTime(d.date, d.source !== "sent"));
      date.addEventListener("mousemove", (ev) => entityCard.hoverOn(this, this.stripMention, ev, null));
      date.addEventListener("mouseleave", () => entityCard.hoverOff());
      parts.push(el("span", { class: "pd-label" }, DATE_SOURCE[d.source] || "Dated"), " ", date);
      if (d.source === "attached" && d.parent)
        parts.push(" ", el("a", { onclick: () => openFromPane(this, "doc:" + d.parent.doc) }, "(the email)"));
    }
    // a file's own created and modified dates, when they say something the date above doesn't
    const shown = (d.date || "").slice(0, 10);
    for (const [k, label] of [["created", "Created"], ["modified", "Modified"]]) {
      const v = d[k];
      if (!v || v.slice(0, 10) === shown) continue;
      if (parts.length) parts.push(el("span", { class: "pd-sep" }, " · "));
      parts.push(el("span", { class: "pd-label" }, label), " ", el("span", { class: "pd-other" }, fmtDateTime(v, true)));
    }
    if (d.date && d.source !== "sent" && d.source !== "attached")
      parts.push(el("span", { class: "pd-note", title: "Metadata dates are often wrong: a template's creation date, or when the file was copied." }, " (from the file's metadata)"));
    this.strip.replaceChildren(...parts);
    this.strip.hidden = !parts.length;
  }

  // everything needed to show this pane again in another window
  spec() {
    return { kind: "document", id: this.id, doc: this.info?.doc ?? null, layer: this.layer, mode: this.mode, sequence: this.sequence,
             marks: this.marks, highlights: this.highlights.filter((h) => !h.temp), selection: this.selection, visible: this.visible,
             current_highlight: this.highlights.filter((h) => !h.temp).indexOf(this.hlCur) };
  }

  // what tags and notes act on: the selection, else the document
  target() { return this.selection || { doc: this.info?.doc }; }
  targets() { return this.info ? [this.target()] : []; }
}

// -- web panes (lists, pages, Claude's panes) --------------------------------------------------

// -- explore maps: laying out a room, for the way the user came (explore.py writes what is in it) --

const GEO = { W: 158, H: 42, GAP: 13, WT: 150, WM: 72, CW: 212, CH: 104, GX: 40, GY: 34, PAD: 26, LBL: 24, TRUNK: 20, WA: 56 };
const CAP = { left: 4, right: 4, top: 2, bottom: 2 };              // a cell drawn there shows this many, then "+N more"
// a Documents cell in groups (explore.py: _groups): a heading's height, the boxes before the pile,
// closed and opened, how far the cards under a pile's top one peek out, and the space between groups
const GROUP = { HH: 19, BOXES: 2, OPEN: 6, PEEK: 4, GG: 16 };
const CELL_HOME = { people: "left", documents: "right", topics: "top", questions: "bottom" };
const CELL_LABEL = { people: "People", documents: "Documents", topics: "Topics", questions: "Questions" };
const VEC = { left: [-1, 0], right: [1, 0], top: [0, -1], bottom: [0, 1] };
const posOf = ([x, y]) => (x < 0 ? "left" : x > 0 ? "right" : y < 0 ? "top" : "bottom");
const OPPOSITE = { left: "right", right: "left", top: "bottom", bottom: "top" };
// the eight ways to turn or mirror the cells (on screen, y down)
const TURNS = [([x, y]) => [x, y], ([x, y]) => [-x, y], ([x, y]) => [x, -y], ([x, y]) => [-x, -y],
               ([x, y]) => [y, x], ([x, y]) => [-y, -x], ([x, y]) => [-y, x], ([x, y]) => [y, -x]];
// Where the cells go so that the room the user came from (in cell `cell`) is on side `side`: of the
// turns that do it, the one that moves fewest cells from their usual places.
function orientFor(cell, side) {
  let best = null;
  for (const t of TURNS) {
    const o = Object.fromEntries(Object.entries(CELL_HOME).map(([c, p]) => [c, posOf(t(VEC[p]))]));
    if (o[cell] !== side) continue;
    const moved = Object.keys(o).filter((c) => o[c] !== CELL_HOME[c]).length;
    if (!best || moved < best.moved) best = { o, moved };
  }
  return best ? best.o : { ...CELL_HOME };
}

const markRecipe = (d, card) => {
  for (const x of d.querySelectorAll("[data-recipe]")) x.setAttribute("aria-pressed", String(x === card));
};
const recipeOf = (card) => ({ recipe: card.dataset.recipe, title: card.dataset.title, ...(card.dataset.about ? { about: card.dataset.about } : {}) });

class WebPane {
  constructor(id, kind, content, title) {
    this.id = id; this.kind = kind; this.content = content; this._title = title; this.link = null;
    this.selected = []; this.form = {}; this.sequence = null; this.cursor = -1;
    this.recipe = null;               // a gallery's card the user clicked (docs/GALLERY.md)
    // an explore map (data-rooms, docs/EXPLORE.md): the room shown, the way back, every step taken,
    // the rooms seen, and the rooms that came with the last update and haven't been visited
    this.rooms = null; this.room = null; this.roomBack = []; this.roomPath = []; this.roomsSeen = new Set();
    this.roomsKnown = null; this.roomsNew = new Set();
    this.root = el("section", { class: "pane", "data-pane": id });
    this.head = el("div", { class: "pane-head" }, el("span", { class: "pane-title" }, title || kind), el("span", { class: "status" }));
    this.frame = el("iframe", { class: "web" });
    this.root.append(this.head, el("div", { class: "pane-body" }, this.frame));
    this.frame.addEventListener("load", () => this.wire());
    this.load(content);
  }
  title() { return this._title || this.kind; }
  load(content) { this.content = content; this.frame.src = `/pane/${content}/index.html`; }
  state() {
    return { id: this.id, kind: this.kind, title: this._title, link: this.link,
      selection: this.selected.map((s) => parseLoc(s)), position: this.cursor >= 0 ? this.cursor + 1 : null,
      length: this.items().length, form: this.form, sequence: this.sequence ? { length: this.sequence.length } : null,
      ...(this.recipe ? { recipe: this.recipe } : {}), ...(this.rooms ? { explore: this.exploreState() } : {}) };
  }
  // "this" (#114): selected text (or a quotation) in a page, a list's rows, or a map's room
  thisLayers() {
    const pane = { what: this.rooms ? "map" : this.kind, pane: this.id, title: this.title(), ...(this.source ? { source: this.source } : {}) };
    if (this.rooms) return this.roomLayers(pane);
    const d = this.doc(), s = d?.getSelection();
    if (s && !s.isCollapsed && s.rangeCount) {
      const r = s.getRangeAt(0);
      const at = r.startContainer.nodeType === 3 ? r.startContainer.parentElement : r.startContainer;
      const q = at?.closest("[data-ref]");
      const block = at?.closest("p, li, h1, h2, h3, h4, h5, h6, td, th, blockquote, pre, dd, dt, figcaption") || d.body;
      const before = d.createRange(), after = d.createRange();
      before.setStart(block, 0); before.setEnd(r.startContainer, r.startOffset);
      after.setStart(r.endContainer, r.endOffset); after.setEnd(block, block.childNodes.length);
      const text = s.toString(), under = headingBefore(block);
      const sel = q ? { what: "quotation", ref: q.dataset.ref, loc: q.querySelector("a[href^='loc:']")?.getAttribute("href").slice(4) ?? null, text: clip(text, 600) }
        : { what: "text", text: clip(text, 4000), before: before.toString().slice(-80), after: after.toString().slice(0, 80) };
      return [sel, { what: "block", text: clip(block.textContent.trim().replace(/\s+/g, " "), 600), ...(under ? { under } : {}) }, pane];
    }
    if (this.recipe) return [{ what: "recipe", ...this.recipe }, pane];
    const rows = this.items();
    const rowText = (r) => clip((r?.children.length ? [...r.children].map((c) => c.textContent.trim()).filter(Boolean).join(" · ")
                                                  : r?.textContent || "").trim().replace(/\s+/g, " "), 300);
    if (this.selected.length) {
      return [{ what: "rows", rows: this.selected.slice(0, 50).map((loc) => ({ loc, text: rowText(rows.find((r) => r.dataset.locator === loc)) })),
                ...(this.selected.length > 50 ? { of: this.selected.length } : {}) }, { ...pane, length: rows.length }];
    }
    if (this.cursor >= 0 && rows[this.cursor]) {
      return [{ what: "row", position: this.cursor + 1, loc: rows[this.cursor].dataset.locator, text: rowText(rows[this.cursor]) }, { ...pane, length: rows.length }];
    }
    return [pane];
  }
  // a map: what is selected in the room (a cell's "…", a date), the room, its exits, the map
  roomLayers(pane) {
    const x = this.exploreState();
    const sec = this.room && this.roomSection(this.room);
    const room = { what: "room", map: x.map, room: x.room, title: x.title, kind: x.kind, ref: x.ref, explored: x.explored };
    const exits = sec ? [...new Map([...sec.querySelectorAll('a.gn[href^="#room-"]')]
      .map((a) => [a.getAttribute("href").slice(6), clip(a.textContent.trim().replace(/\s+/g, " "), 80)])).entries()] : [];
    const near = { what: "exits", rooms: exits.slice(0, 15).map(([id, title]) => ({ room: id, title })), ...(exits.length > 15 ? { of: exits.length } : {}) };
    const map = { ...pane, map: x.map, path: x.path.slice(-10), ...(x.new.length ? { new: x.new } : {}) };
    if (x.more) return [{ what: "cell", more: x.more, room: x.room }, room, near, map];
    if (x.date) return [{ what: "date", ...x.date, room: x.room }, room, near, map];
    return [room, near, map];
  }
  doc() { return this.frame.contentDocument; }
  // the rows to move through: in a map, only the room shown
  items() {
    if (!this.doc()) return [];
    const all = [...this.doc().querySelectorAll("[data-locator]")];
    return this.rooms ? all.filter((x) => !x.closest("section[data-room]")?.hidden) : all;
  }

  // -- explore maps: one room at a time ---------------------------------------------------------
  // The map's HTML holds every room; this shows the current one, moves on #room-ID links,
  // and keeps the room and the path when Claude adds rooms (the content is replaced).
  wireRooms(d) {
    const box = d.querySelector("[data-rooms]");
    this.rooms = box;
    if (!box) return;
    const ids = [...box.querySelectorAll("section[data-room]")].map((x) => x.dataset.room);
    if (this.roomsKnown) for (const i of ids) if (!this.roomsKnown.has(i)) this.roomsNew.add(i);
    this.roomsKnown = new Set(ids);
    const start = ids.includes(this.room) ? this.room : ids.includes(box.dataset.start) ? box.dataset.start : ids[0];
    if (start) this.showRoom(start, false);       // the same room again isn't a step
    // opened at a room (the overview's entities, #113): from the start, so "back" leads to the lobby
    const goal = this.roomGoal;
    this.roomGoal = null;
    if (goal && goal !== this.room && ids.includes(goal)) this.showRoom(goal, true);
    d.defaultView.addEventListener("resize", () => this.fitRoom());
  }
  roomSection(id) { return this.rooms?.querySelector(`section[data-room="${CSS.escape(id)}"]`) || null; }
  showRoom(id, push = true) {
    const sec = this.roomSection(id);
    if (!sec) return toast("That room isn't on the map");
    // moving: which way (where the room was drawn, seen from here), and the new room turned so the
    // room left behind is on the side it was left by; then the drawing slides there
    const old = this.room && this.room !== id ? this.roomSection(this.room) : null;
    const shot = old && !old.hidden && !old.dataset.of && !sec.dataset.of ? this.snapshot(old) : null;
    const way = shot && this.wayTo(old, id);
    // back from a room's own "+N more" list: the room as it was, turned the same way, with the
    // same room marked as where the user came from
    const returning = !!old && old.dataset.of === id;
    if (this.room !== id && !returning) {
      const back = sec.querySelector(`.gin > a.gn[data-cell][href="#room-${CSS.escape(this.room || "")}"]`);
      this.roomOrient = way && back ? orientFor(back.dataset.cell, OPPOSITE[way]) : sec.dataset.of ? this.roomOrient : null;
    }
    if (push && this.room && this.room !== id) this.roomBack.push(this.room);
    // where the user came from: a room's own list, into it or back, isn't a step away from the room;
    // from a list to one of its rooms, it's the list's room
    if (this.room && this.room !== id && !returning && sec.dataset.of !== this.room) this.roomFrom = old?.dataset.of || this.room;
    if (this.room !== id) { this.roomPath.push(id); if (this.roomPath.length > 200) this.roomPath.shift(); }
    if (this.room !== id) this.roomMore = this.roomDate = null;     // a selected "…" or date belongs to its room
    this.room = id;
    this.roomsSeen.add(id);
    this.roomsNew.delete(id);
    const top = old ? old.offsetTop : 0;
    for (const x of this.rooms.querySelectorAll("section[data-room]")) x.hidden = x !== sec;
    this.drawRoomChrome(sec);
    this.layoutRoom(sec);
    this.drawSecondaries(sec);
    this.drawWork(sec);
    this.fitRoom();
    if (shot) this.slide(old, sec, shot, way, top);
    this.cursor = -1; this.selected = [];
    // a document's room shows the document beside the map: the map is for finding, the pane for reading
    if (push && paneExists(this.link)) this.openRoomDoc(sec);
    this.doc().scrollingElement && (this.doc().scrollingElement.scrollTop = 0);
    changed();
  }
  // a document room's document in the pane linked to the map, or a new one beside it if that was closed
  openRoomDoc(sec) {
    if (sec?.dataset.kind !== "doc" || sec.dataset.of) return;
    this.openRoomLoc(sec.dataset.ref);
  }
  openRoomLoc(loc) {
    if (paneExists(this.link)) {
      if (pane(this.link)) reveal(this.link);
      Promise.resolve(callPane(this.link, "seqOpen", { items: [loc], position: 0, from: this.id }, loc)).catch(() => {});
    } else openFromPane(this, loc, true, false);
  }
  // Where each room is drawn now (the room itself, its neighbours, the chips), on screen.
  snapshot(sec) {
    const out = new Map(), gin = sec.querySelector(".gin");
    if (!gin) return out;
    const c = gin.querySelector(".gc");
    if (c) out.set(sec.dataset.room, c.getBoundingClientRect());
    for (const a of gin.querySelectorAll('a.gn[href^="#room-"], a.gsc')) {
      const id = a.getAttribute("href").slice(6);
      if (a.style.display !== "none" && !id.includes("--")) out.set(id, a.getBoundingClientRect());
    }
    return out;
  }
  // which way room `id` lies from the room drawn in `sec`: the side of its cell, or of its chip
  wayTo(sec, id) {
    const a = sec.querySelector(`.gin a[href="#room-${CSS.escape(id)}"]`), c = sec.querySelector(".gin .gc");
    if (!a || !c || a.style.display === "none") return null;
    if (a.dataset.cell) return (this.roomOrient || CELL_HOME)[a.dataset.cell] || null;
    const r = a.getBoundingClientRect(), q = c.getBoundingClientRect();
    const dx = r.left + r.width / 2 - (q.left + q.width / 2), dy = r.top + r.height / 2 - (q.top + q.height / 2);
    return Math.abs(dx) > Math.abs(dy) ? (dx < 0 ? "left" : "right") : (dy < 0 ? "top" : "bottom");
  }
  // The move, animated: what is in both drawings glides from its old place to its new one, the old
  // drawing slides away from the way the user went and fades, the rest of the new one comes in from
  // that way, and its edges fade in last. Nothing, if the system asks for less motion.
  slide(old, sec, shot, way, top) {
    const win = this.doc().defaultView;
    clearTimeout(this.slideTimer);
    this.slideDone?.();
    if (win.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const [vx, vy] = way ? VEC[way] : [0, 0], MS = 340, ease = "cubic-bezier(.3,.7,.3,1)";
    const g = sec.querySelector(".gwrap"), z = parseFloat(g.style.zoom) || 1;
    const fresh = this.snapshot(sec), moved = [], arrived = [];
    // the old drawing stays for a moment, over the new, without what moves into the new
    Object.assign(old.style, { position: "absolute", left: "0", right: "0", top: top + "px", pointerEvents: "none", zIndex: "0" });
    old.hidden = false;
    Object.assign(sec.style, { position: "relative", zIndex: "1" });
    const gone = [];
    for (const e of old.querySelectorAll(".gin .gc, .gin a[href^='#room-']")) {
      const id = e.classList.contains("gc") ? old.dataset.room : e.getAttribute("href").slice(6);
      if (fresh.has(id)) { e.style.visibility = "hidden"; gone.push(e); }
    }
    for (const e of old.querySelectorAll(".ex-nav, .ex-status")) { e.style.visibility = "hidden"; gone.push(e); }
    const gin = sec.querySelector(".gin"), base = gin.getBoundingClientRect();
    for (const e of gin.children) {
      const id = e.classList.contains("gc") ? sec.dataset.room : e.matches("a[href^='#room-']") ? e.getAttribute("href").slice(6) : null;
      const was = id && shot.get(id);
      if (was && e.style.display !== "none") {
        // its own place and size, moved from the old ones: the words reflow rather than stretch
        const to = { left: e.style.left, top: e.style.top, width: e.style.width, height: e.style.height };
        Object.assign(e.style, { left: (was.left - base.left) / z + "px", top: (was.top - base.top) / z + "px",
                                 width: was.width / z + "px", height: was.height / z + "px", zIndex: "4" });
        e.dataset.to = JSON.stringify(to);
        moved.push(e);
      } else {
        Object.assign(e.style, { opacity: "0", transform: `translate(${vx * 36}px, ${vy * 36}px)` });
        arrived.push(e);
      }
    }
    old.getBoundingClientRect();                                        // the starting places, before the move
    Object.assign(old.style, { transition: `opacity ${MS}ms ${ease}, transform ${MS}ms ${ease}`, opacity: "0",
                               transform: `translate(${-vx * 60}px, ${-vy * 60}px)` });
    const props = ["left", "top", "width", "height"].map((k) => `${k} ${MS}ms ${ease}`).join(", ");
    for (const e of moved) { Object.assign(e.style, { transition: props }, JSON.parse(e.dataset.to)); delete e.dataset.to; }
    for (const e of arrived) {
      const late = e.tagName.toLowerCase() === "svg" ? MS * 0.55 : MS * 0.2;
      Object.assign(e.style, { transition: `opacity ${MS * 0.8}ms ease ${late}ms, transform ${MS}ms ${ease} ${late}ms`, opacity: "", transform: "" });
    }
    this.slideDone = () => {
      this.slideDone = null;
      old.hidden = old !== this.roomSection(this.room);
      for (const k of ["position", "left", "right", "top", "pointerEvents", "zIndex", "transition", "opacity", "transform"]) old.style[k] = "";
      for (const k of ["position", "zIndex"]) sec.style[k] = "";
      for (const e of gone) e.style.visibility = "";
      for (const e of [...moved, ...arrived]) for (const k of ["transition", "transform", "transformOrigin", "opacity", "zIndex"]) e.style[k] = "";
    };
    this.slideTimer = setTimeout(() => this.slideDone?.(), MS * 1.6);
  }
  // A room's graph, laid out: its cells where this.roomOrient puts them (the room the user came from
  // on the side they came from), as many of each as fit there, then "+N more", and right-angled edges.
  layoutRoom(sec) {
    const g = sec?.querySelector(".gwrap"), gin = g?.querySelector(".gin");
    if (!gin) return;
    const d = this.doc(), NS = "http://www.w3.org/2000/svg", { W, H, GAP, WT, WM, CW, CH, GX, GY, PAD, LBL, TRUNK, WA } = GEO;
    const orient = this.roomOrient || CELL_HOME, cellAt = {};
    for (const [c, p] of Object.entries(orient)) cellAt[p] = c;
    gin.querySelectorAll(".gen").forEach((e) => e.remove());
    const svg = gin.querySelector("svg.gedges");
    svg.replaceChildren();
    const all = { left: [], right: [], top: [], bottom: [] }, asks = {};
    for (const a of gin.querySelectorAll(":scope > a.gn[data-cell]")) {
      const p = orient[a.dataset.cell] || "top";
      if (a.classList.contains("gask")) asks[p] = a; else all[p].push(a);
    }
    const from = this.roomFrom && "#room-" + this.roomFrom, shown = {}, more = {}, n = {};
    gin.querySelectorAll(".gpiletop").forEach((a) => { a.classList.remove("gpiletop"); delete a.dataset.pile; delete a.dataset.pileTo; });
    // the Documents cell in groups: laid out as blocks, each a heading, boxes, then a pile
    const heads = [...gin.querySelectorAll(":scope > .ghead")], gp = heads.length ? orient.documents || "right" : null;
    const blocks = gp ? this.groupBlocks(sec, heads, all[gp], from) : [];
    if (gp) all[gp] = [];
    for (const p of Object.keys(all)) {
      const xs = all[p], i = xs.findIndex((a) => a.getAttribute("href") === from);
      if (i >= CAP[p]) xs.unshift(...xs.splice(i, 1));           // where the user came from is always drawn
      shown[p] = xs.length <= CAP[p] + 1 ? xs : xs.slice(0, CAP[p]);
      for (const a of xs) a.style.display = shown[p].includes(a) ? "" : "none";
      more[p] = xs.length - shown[p].length;
      n[p] = shown[p].length + (more[p] ? 1 : 0) + (asks[p] ? 1 : 0);
    }
    if (gp) n[gp] = blocks.length + (asks[gp] ? 1 : 0);
    const gsum = (f) => blocks.reduce((t, b) => t + f(b), 0) + Math.max(blocks.length - 1, 0) * GROUP.GG;
    const stack = (p) => p === gp ? gsum((b) => b.h) + (asks[p] ? GAP + H : 0) : n[p] * H + Math.max(n[p] - 1, 0) * GAP;
    const rowW = (p) => p === gp ? gsum(() => W) + (asks[p] ? GAP + WA : 0)
      : shown[p].length * WT + (more[p] ? WM : 0) + (asks[p] ? WA : 0) + Math.max(n[p] - 1, 0) * GAP;
    const rowH = (p) => p === gp ? Math.max(H, ...blocks.map((b) => b.h)) : H;
    const midH = Math.max(CH, stack("left"), stack("right")), wide = Math.max(rowW("top"), rowW("bottom"));
    let x = PAD + (n.left ? W + GX : 0);
    const centerCol = Math.max(x, PAD + (wide - CW) / 2), leftX = centerCol - GX - W, rightX = centerCol + CW + GX;
    let width = Math.max(n.right ? rightX + W : centerCol + CW, centerCol + (CW + wide) / 2) + PAD;
    const topY = n.top ? PAD / 2 + LBL + 8 : null;
    const midY = (n.top ? topY + rowH("top") + GY : PAD / 2) + LBL;
    const bottomY = n.bottom ? midY + midH + GY : null;
    let height = (n.bottom ? bottomY + rowH("bottom") + LBL + 8 : midY + midH) + PAD / 2;
    const cx = centerCol, cy = midY + (midH - CH) / 2, cmx = cx + CW / 2, cmy = cy + CH / 2;
    const put = (e, x, y, w, h) => Object.assign(e.style, { left: x + "px", top: y + "px", width: w + "px", height: h + "px" });
    const gen = (tag, cls, text, x, y, attrs = {}) => {
      const e = d.createElement(tag);
      e.className = cls + " gen";
      if (text) e.textContent = text;
      Object.assign(e.style, { left: x + "px", top: y + "px" });
      for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
      gin.append(e);
      return e;
    };
    const line = (x1, y1, x2, y2, w = 1.8, dash = false) => {
      const l = d.createElementNS(NS, "line");
      for (const [k, v] of Object.entries({ x1, y1, x2, y2, "stroke-width": w })) l.setAttribute(k, v);
      if (dash) { l.setAttribute("stroke-dasharray", "3 3"); l.setAttribute("class", "stub"); }
      svg.append(l);
    };
    const tag = (a, x, y, align) => {
      if (!a.dataset.rel) return;
      const t = gen("span", "gel " + align, a.dataset.rel, x, y, { title: a.dataset.rel });
      t.style.maxWidth = W - 24 + "px";
    };
    const moreNode = (p, x, y, w) => {
      const a = gen("a", "gn gmore", "", x, y, { href: `#room-${sec.dataset.room}--${cellAt[p]}`, title: `${more[p]} more: show them all` });
      a.append(Object.assign(d.createElement("span"), { className: "gt", textContent: `+${more[p]} more` }));
      put(a, x, y, w, H);
    };
    for (const p of ["left", "right"]) {
      if (!n[p]) continue;
      const nx = p === "left" ? leftX : rightX, y0 = midY + (midH - stack(p)) / 2;
      gen("span", "gcell", CELL_LABEL[cellAt[p]], nx, y0 - LBL);
      const trunk = p === "left" ? cx - TRUNK : cx + CW + TRUNK, ends = [cmy];
      const near = p === "left" ? nx + W : nx;
      let k = 0;
      if (p === gp) {                                   // groups, one under another
        let gy = y0;
        for (const b of blocks) {
          for (const ey of this.drawBlock(b, nx, gy, W, gen, put)) {
            ends.push(ey);
            line(near, ey, trunk, ey, 1.6);
          }
          gy += b.h + GROUP.GG;
        }
        if (asks[p]) {
          const ax = p === "left" ? nx + W - WA : nx, ay = gy - GROUP.GG + GAP;
          put(asks[p], ax, ay, WA, H);
          ends.push(ay + H / 2);
          line(p === "left" ? ax + WA : ax, ay + H / 2, trunk, ay + H / 2, 1.4, true);
        }
        line(p === "left" ? cx : cx + CW, cmy, trunk, cmy, 2.2);
        line(trunk, Math.min(...ends), trunk, Math.max(...ends), 2.2);
        continue;
      }
      for (const a of shown[p]) {
        const ny = y0 + k++ * (H + GAP), ey = ny + H / 2;
        put(a, nx, ny, W, H);
        ends.push(ey);
        line(near, ey, trunk, ey, Number(a.dataset.weight) || 1.8);
        tag(a, p === "left" ? nx + W - 8 : nx + 8, ny - 7, p === "left" ? "r" : "l");
      }
      if (more[p]) {
        const my = y0 + k++ * (H + GAP);
        moreNode(p, nx, my, W);
        ends.push(my + H / 2);
        line(near, my + H / 2, trunk, my + H / 2, 1.4);
      }
      if (asks[p]) {
        const ay = y0 + k * (H + GAP), ax = p === "left" ? nx + W - WA : nx;
        put(asks[p], ax, ay, WA, H);
        ends.push(ay + H / 2);
        line(p === "left" ? ax + WA : ax, ay + H / 2, trunk, ay + H / 2, 1.4, true);
      }
      line(p === "left" ? cx : cx + CW, cmy, trunk, cmy, 2.2);
      line(trunk, Math.min(...ends), trunk, Math.max(...ends), 2.2);
    }
    for (const p of ["top", "bottom"]) {
      if (!n[p]) continue;
      const ny = p === "top" ? topY : bottomY, x0 = centerCol + (CW - rowW(p)) / 2;
      gen("span", "gcell", CELL_LABEL[cellAt[p]], x0, p === "top" ? ny - LBL + 4 : ny + rowH(p) + 6);
      const trunk = p === "top" ? cy - TRUNK : cy + CH + TRUNK, ends = [cmx], near = p === "top" ? ny + H : ny;
      let mx = x0;
      if (p === gp) {                                   // groups side by side, one edge each
        for (const b of blocks) {
          const by = p === "top" ? ny + rowH(p) - b.h : ny, ex = mx + W / 2;
          this.drawBlock(b, mx, by, W, gen, put);
          ends.push(ex);
          line(ex, p === "top" ? by + b.h : by, ex, trunk, 1.6);
          mx += W + GROUP.GG;
        }
        if (asks[p]) {
          const ay = p === "top" ? ny + rowH(p) - H : ny;
          put(asks[p], mx, ay, WA, H);
          ends.push(mx + WA / 2);
          line(mx + WA / 2, p === "top" ? ay + H : ay, mx + WA / 2, trunk, 1.4, true);
        }
        line(cmx, p === "top" ? cy : cy + CH, cmx, trunk, 2.2);
        line(Math.min(...ends), trunk, Math.max(...ends), trunk, 2.2);
        continue;
      }
      for (const a of shown[p]) {
        put(a, mx, ny, WT, H);
        const ex = mx + WT / 2;
        ends.push(ex);
        line(ex, near, ex, trunk, Number(a.dataset.weight) || 1.8);
        tag(a, ex, near - 7, "c");
        mx += WT + GAP;
      }
      if (more[p]) {
        moreNode(p, mx, ny, WM);
        ends.push(mx + WM / 2);
        line(mx + WM / 2, near, mx + WM / 2, trunk, 1.4);
        mx += WM + GAP;
      }
      if (asks[p]) {
        put(asks[p], mx, ny, WA, H);
        ends.push(mx + WA / 2);
        line(mx + WA / 2, near, mx + WA / 2, trunk, 1.4, true);
      }
      line(cmx, p === "top" ? cy : cy + CH, cmx, trunk, 2.2);
      line(Math.min(...ends), trunk, Math.max(...ends), trunk, 2.2);
    }
    const c = gin.querySelector(".gc");
    put(c, cx, cy, CW, CH);
    // the dates, under everything
    const tl = gin.querySelector(".gtl");
    if (tl) {
      const tw = parseFloat(tl.style.width), th = parseFloat(tl.style.height);
      width = Math.max(width, tw + 2 * PAD);
      Object.assign(tl.style, { left: (width - tw) / 2 + "px", top: height - PAD / 2 + 8 + "px" });
      height += th + 8;
    }
    svg.setAttribute("width", width); svg.setAttribute("height", height);
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    g.dataset.w = width; g.dataset.h = height;
    Object.assign(g.style, { width: width + "px", height: height + "px" });
  }
  // A grouped Documents cell's groups (explore.py: _groups), each: its heading, its first boxes, and
  // the rest as a pile, its top card drawn whole and the ones under it only peeking out. A closed
  // pile opens (more boxes) when clicked; one still left after that leads to the group's own room.
  groupBlocks(sec, heads, nodes, from) {
    const { H, GAP } = GEO, { HH, BOXES, OPEN, PEEK } = GROUP;
    this.roomPiles ||= new Set();
    return heads.map((head) => {
      const gid = head.dataset.group, xs = nodes.filter((a) => a.dataset.group === gid);
      const i = xs.findIndex((a) => a.getAttribute("href") === from);
      if (i > 0) xs.unshift(...xs.splice(i, 1));          // where the user came from is always drawn
      const open = this.roomPiles.has(sec.dataset.room + "|" + gid), k = open ? OPEN : BOXES;
      const total = Math.max(Number(head.dataset.total) || 0, xs.length);
      const whole = total <= k + 1;                       // a pile of one is just a box
      const boxes = whole ? xs : xs.slice(0, k), top = whole ? null : xs[k] || null;
      for (const a of xs) a.style.display = boxes.includes(a) || a === top ? "" : "none";
      const cards = boxes.length + (top ? 1 : 0);
      return { head, gid, open, boxes, top, hidden: total - cards,
               to: open && head.getAttribute("href") || "",
               h: HH + cards * (H + GAP) - (cards ? GAP : 0) + (top ? 2 * PEEK : 0) };
    });
  }
  drawBlock(b, x, y, w, gen, put) {
    const { H, GAP } = GEO, { HH, PEEK } = GROUP, mids = [];
    Object.assign(b.head.style, { left: x + "px", top: y + "px", width: w + "px", height: HH + "px" });
    let yy = y + HH;
    for (const a of b.boxes) { put(a, x, yy, w, H); mids.push(yy + H / 2); yy += H + GAP; }
    if (b.top) {
      const tip = b.open ? `${b.hidden} more: all of them, in their own room` : `${b.hidden} more: show some`;
      const mark = (e) => { e.dataset.pile = b.gid; e.dataset.pileTo = b.to; e.title = tip; return e; };
      for (const i of [2, 1]) put(mark(gen("span", "gpile", "", 0, 0)), x + i * PEEK, yy + i * PEEK, w, H);
      put(b.top, x, yy, w, H);
      mark(b.top).classList.add("gpiletop");
      mark(gen("span", "gpilen", `+${b.hidden}`, x + w - 4, yy - 7));
      mids.push(yy + H / 2);
    }
    return mids;
  }
  // The user's earlier rooms two steps away, as small chips beside the neighbour that leads to them,
  // so where they came from stays in sight. Their place says nothing about their kind (the colour
  // does): each goes in the free space nearest its neighbour, inside the drawing if it can.
  drawSecondaries(sec) {
    const g = sec?.querySelector(".gwrap"), gin = g?.querySelector(".gin");
    if (!gin) return;
    const d = this.doc(), NS = "http://www.w3.org/2000/svg";
    gin.querySelectorAll(".gsc, svg.gsec").forEach((e) => e.remove());
    const W0 = Number(g.dataset.w), H0 = Number(g.dataset.h);
    Object.assign(g.style, { width: W0 + "px", height: H0 + "px", zoom: "1" });
    Object.assign(gin.style, { left: "0px", top: "0px" });
    g.dataset.wNow = W0;
    if (sec.dataset.of) return;
    const here = this.room, shown = new Map();
    for (const a of gin.querySelectorAll('a.gn[href^="#room-"]')) shown.set(a.getAttribute("href").slice(6), a);
    const recent = [...new Set([...this.roomPath].reverse())].filter((r) => r !== here);
    const rank = (r) => { const i = recent.indexOf(r); return i < 0 ? 1e9 : i; };
    const picks = [], perP = new Map();
    for (const sid of recent.slice(0, 10)) {
      if (picks.length >= 4) break;
      if (shown.has(sid)) continue;
      const ps = (this.roomSection(sid)?.dataset.adj || "").split(" ").filter((p) => shown.has(p) && (perP.get(p) || 0) < 2);
      if (!ps.length) continue;
      const p = ps.sort((a, b) => rank(a) - rank(b))[0];
      perP.set(p, (perP.get(p) || 0) + 1);
      picks.push([sid, p]);
    }
    if (!picks.length) return;
    // what is already drawn, in the drawing's px
    const base = gin.getBoundingClientRect();
    const box = (e) => { const r = e.getBoundingClientRect(); return { x: r.left - base.left, y: r.top - base.top, w: r.width, h: r.height }; };
    const obstacles = [...gin.children].filter((e) => e.tagName.toLowerCase() !== "svg").map(box).filter((r) => r.w && r.h);
    for (const l of gin.querySelectorAll("svg.gedges line")) {         // the edges already drawn, as thin boxes
      const [x1, y1, x2, y2] = ["x1", "y1", "x2", "y2"].map((k) => Number(l.getAttribute(k)));
      obstacles.push({ x: Math.min(x1, x2) - 1, y: Math.min(y1, y2) - 1, w: Math.abs(x2 - x1) + 2, h: Math.abs(y2 - y1) + 2, edge: true });
    }
    const hit = (a, b, m = 0) => a.x < b.x + b.w + m && b.x < a.x + a.w + m && a.y < b.y + b.h + m && b.y < a.y + a.h + m;
    // the edge: out of the neighbour's nearer side, then (if need be) a turn into the chip
    const route = (P, c) => {
      const pcx = P.x + P.w / 2, pcy = P.y + P.h / 2, ccx = c.x + c.w / 2, ccy = c.y + c.h / 2;
      const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
      if (c.x >= P.x + P.w || c.x + c.w <= P.x) {             // beside it
        const sx = c.x >= P.x + P.w ? P.x + P.w : P.x, ex = c.x >= P.x + P.w ? c.x : c.x + c.w;
        const y = clamp(ccy, P.y + 6, P.y + P.h - 6);
        if (y >= c.y + 3 && y <= c.y + c.h - 3) return [[sx, y, ex, y]];
        return [[sx, y, ccx, y], [ccx, y, ccx, ccy < y ? c.y + c.h : c.y]];
      }
      const x = clamp(ccx, P.x + 8, P.x + P.w - 8), sy = ccy < pcy ? P.y : P.y + P.h;
      return [[x, sy, x, ccy < pcy ? c.y + c.h : c.y]];
    };
    const sameBox = (a, b) => Math.abs(a.x - b.x) < 1 && Math.abs(a.y - b.y) < 1 && Math.abs(a.w - b.w) < 1;
    const crosses = ([x1, y1, x2, y2], r) => {
      const seg = { x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x2 - x1) || 1, h: Math.abs(y2 - y1) || 1 };
      return r.edge ? hit(seg, r) : hit(seg, r, 3);
    };
    const svg = d.createElementNS(NS, "svg");
    svg.setAttribute("class", "gsec");
    const placed = [];
    for (const [sid, pid] of picks) {
      const ssec = this.roomSection(sid), P = box(shown.get(pid));
      const a = d.createElement("a");
      a.className = `gsc k-${ssec.dataset.kind}` + (ssec.dataset.explored === "1" ? "" : " unexplored");
      a.href = "#room-" + sid;
      const t = ssec.dataset.title.replace(/^\s*((re|aw|sv|fwd?|wg)\s*:\s*)+/i, "");
      a.title = `${ssec.dataset.title} · you were here · next to ${this.roomSection(pid)?.dataset.title || pid}`;
      a.append(Object.assign(d.createElement("span"), { textContent: t }));
      gin.append(a);
      const cw = Math.ceil(a.getBoundingClientRect().width), ch = Math.ceil(a.getBoundingClientRect().height);
      let best = null;
      for (let y = -ch - 40; y <= H0 + 40; y += 6) for (let x = -cw - 60; x <= W0 + 60; x += 6) {
        const c = { x, y, w: cw, h: ch };
        if (obstacles.some((o) => hit(c, o, 7))) continue;
        const gx = Math.max(P.x - (x + cw), x - (P.x + P.w), 0), gy = Math.max(P.y - (y + ch), y - (P.y + P.h), 0);
        let score = Math.hypot(gx, gy);
        if (gx + gy < 12) continue;                                   // room for an edge
        if (gx + gy < 16) score += 10 * (16 - gx - gy);               // and enough of one to see
        score += 4 * (Math.max(0, -x) + Math.max(0, x + cw - W0) + Math.max(0, -y) + Math.max(0, y + ch - H0));
        const segs = route(P, c);
        if (obstacles.some((o) => !o.edge && !sameBox(o, P) && segs.some((sg) => crosses(sg, o)))) score += 400;
        score += 30 * obstacles.filter((o) => o.edge && segs.some((sg) => crosses(sg, o))).length;
        if (!best || score < best.score) best = { score, c, segs };
      }
      if (!best) { a.remove(); continue; }
      Object.assign(a.style, { left: best.c.x + "px", top: best.c.y + "px" });
      obstacles.push(best.c);
      placed.push(best.c);
      for (const [x1, y1, x2, y2] of best.segs) {
        const l = d.createElementNS(NS, "line");
        for (const [k, v] of Object.entries({ x1, y1, x2, y2 })) l.setAttribute(k, v);
        svg.append(l);
      }
    }
    gin.prepend(svg);
    // grow the drawing to hold what went outside it, shifting it right or down for what went left or up
    const minX = Math.min(0, ...placed.map((c) => c.x - 6)), minY = Math.min(0, ...placed.map((c) => c.y - 6));
    const maxX = Math.max(W0, ...placed.map((c) => c.x + c.w + 6)), maxY = Math.max(H0, ...placed.map((c) => c.y + c.h + 6));
    Object.assign(gin.style, { left: -minX + "px", top: -minY + "px" });
    Object.assign(g.style, { width: maxX - minX + "px", height: maxY - minY + "px" });
    g.dataset.wNow = maxX - minX;
  }
  // the drawing is laid out in px: scaled down to the pane's width, never up
  fitRoom() {
    const g = this.room && this.roomSection(this.room)?.querySelector(".gwrap");
    if (!g) return;
    const avail = this.doc().documentElement.clientWidth - 24, w = Number(g.dataset.wNow || g.dataset.w) || g.offsetWidth;
    g.style.zoom = String(Math.min(1, avail / w));
  }
  roomBackTo() {
    const id = this.roomBack.pop();
    if (id) this.showRoom(id, false);
    else toast("This is where you started");
  }
  // the parts that depend on the walk, not the map: the path (only the last few steps, so it
  // never crowds the room), what's new since Claude last added rooms, and the back link
  drawRoomChrome(sec) {
    const d = this.doc(), title = (id) => this.roomSection(id)?.dataset.title || id;
    const link = (id) => { const a = d.createElement("a"); a.href = "#room-" + id; a.textContent = title(id); return a; };
    const trail = [...this.roomBack, this.room];
    const path = $("[data-room-path]", sec);
    if (path) {
      const shown = trail.slice(-4), parts = [];
      if (trail.length > shown.length) { const s = d.createElement("span"); s.textContent = "…"; s.title = `${trail.length - shown.length} earlier`; parts.push(s); }
      shown.forEach((id, i) => {
        if (i === shown.length - 1) { const b = d.createElement("b"); b.textContent = title(id); parts.push(b); }
        else parts.push(link(id));
      });
      path.replaceChildren(...parts.flatMap((x, i) => i ? [d.createTextNode(" › "), x] : [x]));
    }
    const back = $("[data-room-back]", sec);
    if (back) back.classList.toggle("ex-disabled", !this.roomBack.length);
    // the room the user just left, among this one's neighbours: where they came from
    for (const a of sec.querySelectorAll("a.gn")) {
      const from = !!this.roomFrom && a.getAttribute("href") === "#room-" + this.roomFrom;
      a.classList.toggle("ex-from", from);
      if (from) a.title = "where you came from · " + a.title.replace(/^where you came from · /, "");
    }
    const fresh = [...this.roomsNew].filter((x) => !this.roomsSeen.has(x));
    for (const a of this.rooms.querySelectorAll('a[href^="#room-"]'))
      a.classList.toggle("ex-new", fresh.includes(a.getAttribute("href").slice(6)));
    // what's new *here*: new rooms elsewhere on the map wait until the user is next to them
    const here = new Set([...sec.querySelectorAll("a.gn.ex-new")].map((a) => a.getAttribute("href")));
    // a selected "…": "this" is more of its cell, and the status line says so
    for (const a of sec.querySelectorAll("a.gask")) a.classList.toggle("ex-sel", this.roomMore === a.dataset.more);
    for (const a of sec.querySelectorAll("a.gtick, a.gspan")) a.classList.toggle("ex-sel", this.roomDate?.el === a);
    const st = $(".ex-status", sec);
    if (st) {
      st.dataset.plain ??= st.textContent;
      const day = this.roomDate && new Date(this.roomDate.date + "T12:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
      st.textContent = this.roomMore ? `Ask your agent about this to find more ${this.roomMore}`
        : this.roomDate ? `Ask your agent about this to see what happened around ${day}` : st.dataset.plain;
      st.classList.toggle("on", !!(this.roomMore || this.roomDate));
    }
    const nw = $("[data-room-new]", sec);
    if (nw) nw.textContent = here.size ? `✦ ${here.size} new here` : "";
    this.drawWork(sec);
  }
  // The map's workers (worker.py): the "…" one is filling, a mark on the rooms where one is at
  // work, how many are at work in the nav, and this room's in the status line, with Stop; a
  // selected "…" a worker could fill offers to start one.
  drawWork(sec) {
    if (!sec || !this.rooms) return;
    const d = this.doc(), map = this.rooms.dataset.map, rid = sec.dataset.of || sec.dataset.room;
    const jobs = [...WORK.values()].filter((w) => w.map === map), atWork = jobs.filter(working);
    const busy = new Set(atWork.map((w) => w.room));
    for (const a of sec.querySelectorAll('a.gn[href^="#room-"], a.gsc'))
      a.classList.toggle("busy", busy.has(a.getAttribute("href").slice(6)));
    for (const a of sec.querySelectorAll("a.gtick[data-worker], a.gspan[data-worker]")) {
      const w = WORK.get(workKey(map, rid, "near", a.dataset.from));
      a.classList.toggle("working", !!w && w.state !== "queued" && working(w));
      a.classList.toggle("queued", !!w && w.state === "queued");
    }
    for (const a of sec.querySelectorAll("a.gask[data-worker]")) {
      const w = WORK.get(workKey(map, rid, a.dataset.worker)), on = !!w && working(w);
      if (w && !w.what) Object.assign(w, { what: a.dataset.workWhat, one: a.dataset.workOne });  // a job from before a reload
      a.classList.toggle("working", on);
      $(".gt", a).textContent = on ? (w.found ? String(w.found) : "") : "…";
      if (on) a.title = `An agent is looking for ${workWhat(w)}: ${w.text || "starting"}`;
    }
    const nav = $(".ex-nav", sec);
    let ind = nav && $(".ex-work", nav);
    if (nav && !ind) { ind = d.createElement("a"); ind.className = "ex-work"; ind.dataset.workGo = ""; nav.append(ind); }
    if (ind) {
      const waiting = atWork.filter((w) => w.state === "queued").length, busy = atWork.length - waiting;
      ind.textContent = !atWork.length ? "" : `⟳ ${busy === 1 ? "an agent" : `${busy} agents`} at work`
        + (waiting ? `, ${waiting} waiting` : "");
      ind.title = atWork.map((w) => `${w.title}: ${w.text || "starting"}`).join("\n") + (atWork.length ? "\nClick to go there" : "");
    }
    const st = $(".ex-status", sec);
    if (!st) return;
    st.title = "";
    const sel = this.roomMore && $("a.gask.ex-sel[data-worker]", sec);
    const dsel = this.roomDate?.el?.dataset.worker ? nearWork(this.roomDate.el) : null;
    // the job the status line is about: the selected date's, else one at work here, else the "…"'s
    const here = jobs.filter((w) => w.room === rid);
    const job = dsel ? WORK.get(workKey(map, rid, "near", dsel.date))
      : here.find(working) || here.find((w) => w.task !== "near") || here.at(-1);
    const more = here.filter((w) => working(w) && w !== job).length;
    const also = more ? ` · ${more} more ${more === 1 ? "agent" : "agents"} at work here` : "";
    const button = (text, act, extra = {}) => {
      const b = d.createElement("button");
      b.textContent = text;
      Object.assign(b.dataset, { workAct: act, ...extra });
      return b;
    };
    let line = null;
    if (job && working(job)) {
      line = [(job.state === "queued" ? `An agent will look for ${workWhat(job)} when one is free`
               : `An agent is looking for ${workWhat(job)} · ${job.text || "starting"}`)
              + (job.found ? ` · ${job.found} found` : "") + also + " ", button("Stop", "stop", { key: job.key })];
    } else if (job && job.state === "failed") {
      line = [`The agent couldn't look: ${job.error || "it stopped"} `,
              button("Try again", "start", { room: rid, task: job.task, ...(job.date ? { date: job.date, until: job.until } : {}) })];
    } else if (dsel) {
      const n = job?.state === "done" ? job.found : null;
      line = [(n === null ? "" : `The agent found ${n} ${workWhat(job, n)}. `)
              + `Ask your agent about this to see what happened around ${dsel.day}, or `,
              button(`Let an agent look ${n === null ? "" : "again "}for ${dsel.what}`, "start",
                     { room: rid, task: "near", date: dsel.date, until: dsel.until }), also];
    } else if (job && job.state === "done" && !sel) {
      // a second look finds only what's new (#109)
      const n = job.found, again = job.before > 0;
      line = [(again && !n ? `The agent found no new ${workWhat(job)}`
               : `The agent found ${n}${again ? " more" : ""} ${workWhat(job, n)}`)
              + (job.searches ? ` (${job.searches} ${job.searches === 1 ? "search" : "searches"})` : "") + also];
      st.title = job.summary || "";
    } else if (sel) {
      const looked = sel.dataset.worked;
      line = ["Ask your agent about this to find more documents, or ",
              button(`Let an agent look ${looked ? "again " : ""}for ${sel.dataset.workWhat}`, "start",
                     { room: rid, task: sel.dataset.worker }),
              ...(looked ? [` (last looked ${looked})`] : [])];
    }
    if (line) { st.replaceChildren(...line.map((x) => typeof x === "string" ? d.createTextNode(x) : x)); st.classList.add("on"); }
  }
  // The right-click menu on a map (#110): on a "…" an agent could fill, the room's own card, or a
  // neighbour's node, an agent for that room (or Stop, while one is at it); and what a click would do.
  roomMenu(t) {
    const tick = t.closest("a.gtick[data-worker], a.gspan[data-worker]");
    if (tick) {
      const rid = this.roomSection(this.room)?.dataset.of || this.room, nw = nearWork(tick), map = this.rooms.dataset.map;
      const job = WORK.get(workKey(map, rid, "near", nw.date));
      // every date of this timeline at once (#136): the viewer runs a few agents at a time and queues the rest
      const idle = (el) => { const w = WORK.get(workKey(map, rid, "near", el.dataset.from)); return !w || !working(w); };
      const all = [...new Map([...this.roomSection(this.room).querySelectorAll("a.gtick[data-worker], a.gspan[data-worker]")]
        .map((el) => [el.dataset.from, el])).values()].filter(idle);
      return [job && working(job)
        ? { label: `Stop the agent looking for ${workWhat(job)}`, onclick: () => post({ type: "worker-stop", pane: this.id, key: job.key }) }
        : { label: `Let an agent look for ${nw.what}`, hint: "double-click", onclick: () => this.startWork(rid, "near", nw) },
        ...(all.length > 1 ? [{ label: `Let agents look near each of the ${all.length} dates here`,
                                hint: "a few at a time", onclick: () => all.forEach((el) => this.startWork(rid, "near", nearWork(el))) }] : []),
        { label: this.roomDate?.el === tick ? "Unselect" : `Select: ask your agent about ${nw.day}`, onclick: () => tick.click() }];
    }
    const ask = t.closest("a.gask"), card = !ask && t.closest(".gc");
    const node = !ask && !card && t.closest('a.gn[href^="#room-"]:not(.gmore, [data-pile]), a.ghead[href^="#room-"]');
    if (!ask && !node && !card) return null;
    const here = this.roomSection(this.room), rid = here?.dataset.of || this.room;
    const room = node ? decodeURIComponent(node.getAttribute("href").slice(6)) : rid;
    const w = ask ? (ask.dataset.worker ? ask : null) : this.roomSection(room)?.querySelector("a.gask[data-worker]");
    const items = [];
    if (w) {
      const task = w.dataset.worker;
      const job = WORK.get(workKey(this.rooms.dataset.map, room, task));
      items.push(job && working(job)
        ? { label: `Stop the agent looking for ${workWhat(job)}`,
            onclick: () => post({ type: "worker-stop", pane: this.id, key: job.key }) }
        : { label: `Let an agent look ${w.dataset.worked ? "again " : ""}for ${w.dataset.workWhat}`,
            hint: w.dataset.worked ? `last looked ${w.dataset.worked}` : (ask ? "double-click" : ""),
            onclick: () => this.startWork(room, task) });
    }
    if (ask) items.push({ label: this.roomMore === ask.dataset.more ? "Unselect" : `Select: ask your agent about more ${ask.dataset.more}`,
                          onclick: () => ask.click() });
    if (node && room !== rid) items.push({ label: `Go to ${this.roomSection(room)?.dataset.title || "it"}`, onclick: () => this.showRoom(room) });
    // a new map from this room (#131), in a tab of its own: a copy of this one, starting there
    if (!ask && room !== "lobby") items.push({ label: "Open in a new tab", hint: node ? "ctrl-click" : "",
      title: "A new map, a copy of this one that starts from here: the two go their own ways",
      onclick: () => this.branchRoom(room) });
    return items.length ? items : null;
  }
  branchRoom(room) {
    openPane("branch", `${this.rooms.dataset.map}/${room}`, this);
  }
  // near: `date` is nearWork's (a date on the timeline); the others' words are on their "…"
  startWork(room, task, date = null) {
    const sec = this.roomSection(room), map = this.rooms.dataset.map, key = workKey(map, room, task, date?.date);
    if (WORK.get(key) && working(WORK.get(key))) return toast(`An agent is looking for ${workWhat(WORK.get(key))} already`);
    const title = (id) => this.roomSection(id)?.dataset.title || id;
    const ask = sec?.querySelector(`a.gask[data-worker="${task}"]`);
    WORK.set(key, { key, map, room, task, pane: this.id, title: sec?.dataset.title || room,
                    what: date ? date.what : ask?.dataset.workWhat, one: date ? date.one : ask?.dataset.workOne,
                    ...(date ? { date: date.date, until: date.until } : {}), state: "starting", found: 0, text: "starting" });
    this.roomMore = null;
    post({ type: "worker-start", pane: this.id, task, map, room, path: [...this.roomBack.slice(-5), room].map(title),
           ...(date ? { date: date.date, until: date.until } : {}) });
    redrawWork();
  }
  exploreState() {
    const sec = this.room && this.roomSection(this.room);
    return { map: this.rooms.dataset.map, room: sec?.dataset.of || this.room, ...(sec?.dataset.of ? { showing: this.room } : {}),
             ...(this.roomMore ? { more: this.roomMore } : {}),
             ...(this.roomDate ? { date: { date: this.roomDate.date, what: this.roomDate.what, ...(this.roomDate.loc ? { loc: this.roomDate.loc } : {}) } } : {}),
             title: sec?.dataset.title, kind: sec?.dataset.kind, ref: sec?.dataset.ref, explored: sec?.dataset.explored === "1",
             path: this.roomPath.slice(-30), back: this.roomBack.slice(-10),
             new: [...this.roomsNew].filter((x) => !this.roomsSeen.has(x)) };
  }

  wire() {
    themeFrame(this.frame);
    const d = this.doc();
    if (!d || !d.body) return;
    for (const ev of ["selectionchange", "mouseup", "keyup"]) d.addEventListener(ev, statusSoon, ev !== "selectionchange");     // "this" (#114)
    d.addEventListener("keydown", onKey);
    d.addEventListener("mousedown", () => { focus(this.id); hideMenu(); }, true);
    timelineOrient(d);
    // an explore map's right-click menu (#110): an agent for the room or a neighbour, without the status line
    d.addEventListener("contextmenu", (ev) => {
      const items = this.rooms && this.roomMenu(ev.target);
      if (!items) return;
      ev.preventDefault();
      const fr = this.frame.getBoundingClientRect();
      showMenu(pointAnchor(fr.left + ev.clientX, fr.top + ev.clientY), items, "left");
    });
    d.addEventListener("click", (ev) => {
      const a = ev.target.closest("a[href]");
      if (a && a.getAttribute("href").startsWith("loc:")) {
        ev.preventDefault();
        // a quotation clicked in a page: "this", for the document it opens (#114); text inside a link
        // can't be drag-selected, so the click is how a quotation is picked
        const q = a.closest("[data-ref]");
        adhoc.lastQuote = q ? { pane: this.id, ref: q.dataset.ref, loc: a.getAttribute("href").slice(4),
                                text: clip(q.textContent.trim().replace(/\s+/g, " "), 600) } : null;
        openFromPane(this, a.getAttribute("href").slice(4), true, false, a.dataset.mode);
        return;
      }
      // a timeline's layout (#128): vertical or horizontal, for every timeline from now on
      const orient = ev.target.closest("[data-tl-orient]");
      if (orient) { prefSet("adhoc.timelineOrient", orient.dataset.tlOrient); for (const p of adhoc.panes) if (p.doc?.()) timelineOrient(p.doc()); return; }
      // the gallery: a click only selects, and the user asks for "this one"
      const card = ev.target.closest("[data-recipe]");
      if (card) { ev.preventDefault(); this.pickRecipe(card); return; }
      // a worker: start or stop one (the status line's buttons), or go to where one is at work
      const act = this.rooms && ev.target.closest("[data-work-act]");
      if (act) {
        ev.preventDefault();
        if (act.dataset.workAct === "stop") post({ type: "worker-stop", pane: this.id, key: act.dataset.key });
        else this.startWork(act.dataset.room, act.dataset.task,
                            act.dataset.date ? { ...nearWork({ dataset: { from: act.dataset.date, until: act.dataset.until } }) } : null);
        return;
      }
      if (this.rooms && ev.target.closest("[data-work-go]")) {
        ev.preventDefault();
        const w = [...WORK.values()].find((w) => w.map === this.rooms.dataset.map && working(w) && w.room !== this.room);
        if (w) this.showRoom(w.room);
        return;
      }
      // a cell's "…": select it (or unselect), so "this" is more of that cell
      if (a && this.rooms && a.classList.contains("gask")) {
        ev.preventDefault();
        this.roomMore = this.roomMore === a.dataset.more ? null : a.dataset.more;
        this.roomDate = null;
        this.drawRoomChrome(this.roomSection(this.room));
        changed();
        return;
      }
      // a date on the timeline: its words in the document beside, and it is "this"
      if (a && this.rooms && (a.classList.contains("gtick") || a.classList.contains("gspan"))) {
        ev.preventDefault();
        const same = this.roomDate?.el === a;
        this.roomDate = same ? null : { el: a, date: a.dataset.date, what: a.dataset.what, loc: a.dataset.loc || null };
        this.roomMore = null;
        if (!same && a.dataset.loc) this.openRoomLoc(a.dataset.loc);
        this.drawRoomChrome(this.roomSection(this.room));
        changed();
        return;
      }
      // a pile of documents: open it (more of them), or, opened, go to all of them in their room
      const pile = this.rooms && ev.target.closest("[data-pile]");
      if (pile) {
        ev.preventDefault();
        const sec = this.roomSection(this.room);
        if (pile.dataset.pileTo) this.showRoom(decodeURIComponent(pile.dataset.pileTo.slice(6)));
        else {
          this.roomPiles.add(this.room + "|" + pile.dataset.pile);
          this.layoutRoom(sec); this.drawSecondaries(sec); this.drawWork(sec); this.fitRoom();
        }
        return;
      }
      const gc = this.rooms && ev.target.closest(".gc");
      // the room's whole title and note; for a document, the document again too
      if (gc) { gc.classList.toggle("open"); this.openRoomDoc(gc.closest("section[data-room]")); return; }
      if (a && this.rooms && /^#(room-|back$)/.test(a.getAttribute("href"))) {
        ev.preventDefault();
        const h = a.getAttribute("href");
        // ctrl-click (or ⌘): the room in a tab of its own, as a browser opens a link (#131)
        if ((ev.ctrlKey || ev.metaKey) && h !== "#back" && !a.matches(".gmore")) { this.branchRoom(decodeURIComponent(h.slice(6))); return; }
        if (h === "#back") this.roomBackTo(); else this.showRoom(decodeURIComponent(h.slice(6)));
        return;
      }
      if (a && a.getAttribute("href").startsWith("#")) {
        // in-page links (footnotes, a page's checks): scroll there, opening a <details> it is or is in
        ev.preventDefault();
        const id = decodeURIComponent(a.getAttribute("href").slice(1));
        const target = id && d.getElementById(id);
        if (target) {
          for (let x = target; x; x = x.parentElement) if (x.tagName === "DETAILS") x.open = true;
          target.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
        return;
      }
      if (a && /^[a-z]+:/i.test(a.getAttribute("href")) && !a.getAttribute("href").startsWith("adhoc:")) { ev.preventDefault(); return; }
      const item = ev.target.closest("[data-locator]");
      if (item && !ev.target.closest("input,select,textarea,button,label")) this.select(item, ev.shiftKey, ev.ctrlKey || ev.metaKey);
    });
    d.addEventListener("dblclick", (ev) => {
      // a "…" an agent could fill: double-click starts one (#110)
      const tick = this.rooms && ev.target.closest("a.gtick[data-worker], a.gspan[data-worker]");
      if (tick) {                     // a date: an agent for the documents near it
        ev.preventDefault();
        const rid = this.roomSection(this.room)?.dataset.of || this.room;
        const nw = nearWork(tick), job = WORK.get(workKey(this.rooms.dataset.map, rid, "near", nw.date));
        if (!job || !working(job)) this.startWork(rid, "near", nw);
        return;
      }
      const ask = this.rooms && ev.target.closest("a.gask[data-worker]");
      if (ask) {
        ev.preventDefault();
        const here = this.roomSection(this.room), rid = here?.dataset.of || this.room;
        const job = WORK.get(workKey(this.rooms.dataset.map, rid, ask.dataset.worker));
        if (!job || !working(job)) this.startWork(rid, ask.dataset.worker);
        return;
      }
      const item = ev.target.closest("[data-locator]");
      if (item) openFromPane(this, item.dataset.locator, true, true);
    });
    d.addEventListener("submit", (ev) => {
      ev.preventDefault();
      const action = ev.target.getAttribute("action") || "";
      if (!action.startsWith("svc:")) return toast("Form values are recorded for your agent; this form has no service.");
      const values = {};
      for (const [k, v] of new FormData(ev.target, ev.submitter)) (values[k] ??= []).push(v);
      for (const k in values) if (values[k].length === 1) values[k] = values[k][0];
      serve(this, action.slice(4), { form: values, selection: this.selected, pane: this.id });
    });
    const record = (ev) => {
      const f = ev.target;
      if (!f.name) return;
      if (f.type === "checkbox") {
        const all = [...d.querySelectorAll(`input[type=checkbox][name="${CSS.escape(f.name)}"]`)].filter((x) => x.checked).map((x) => x.value);
        this.form[f.name] = all;
      } else if (f.type === "radio") { if (f.checked) this.form[f.name] = f.value; }
      else this.form[f.name] = f.value;
      changed();
    };
    d.addEventListener("change", record);
    d.addEventListener("input", record);
    const seq = d.querySelector("[data-sequence]");
    if (seq && !this.sequence) this.sequence = [...seq.querySelectorAll("[data-locator]")].map((x) => x.dataset.locator);
    // shown again (other suggestions, a moved pane): the card chosen stays so, if it's still there
    const chosen = this.recipe && d.querySelector(`[data-recipe="${CSS.escape(this.recipe.recipe)}"]`);
    if (chosen) { markRecipe(d, chosen); this.recipe = recipeOf(chosen); } else this.recipe = null;
    this.wireRooms(d);
    fillAttributes(d);
    this.markVisited();
    changed();
  }
  markVisited() {
    const seen = new Set(adhoc.history.map((h) => parseLoc(h.loc).doc));
    for (const it of this.items()) {
      try { it.classList.toggle("adhoc-visited", seen.has(parseLoc(it.dataset.locator).doc)); } catch {}
    }
  }
  // a card in the gallery: the one chosen, and "this" until another is
  pickRecipe(card) {
    markRecipe(this.doc(), card);
    this.recipe = recipeOf(card);
    changed(); statusSoon();
  }
  select(item, extend = false, toggle = false) {
    const items = this.items();
    const idx = items.indexOf(item);
    if (toggle) item.classList.toggle("adhoc-selected");
    else if (extend && this.cursor >= 0) {
      const [a, b] = [Math.min(this.cursor, idx), Math.max(this.cursor, idx)];
      items.forEach((x, i) => x.classList.toggle("adhoc-selected", i >= a && i <= b));
    } else items.forEach((x) => x.classList.toggle("adhoc-selected", x === item));
    items.forEach((x) => x.classList.toggle("adhoc-current", x === item));
    this.cursor = idx;
    this.selected = items.filter((x) => x.classList.contains("adhoc-selected")).map((x) => x.dataset.locator);
    item.scrollIntoView({ block: "nearest" });
    if (paneExists(this.link)) {
      if (pane(this.link)) reveal(this.link);
      const loc = item.dataset.locator;
      const seq = this.sequence || items.map((x) => x.dataset.locator);
      const pos = seq.indexOf(loc);
      Promise.resolve(callPane(this.link, "seqOpen", { items: seq, position: pos >= 0 ? pos : 0, from: this.id }, loc))
        .then(() => this.markVisited());
    }
    changed();
  }
  move(delta) {
    const items = this.items();
    if (!items.length) return;
    const next = Math.max(0, Math.min(items.length - 1, (this.cursor < 0 ? -1 : this.cursor) + delta));
    this.select(items[next]);
  }
  // keep in step when the linked document pane moves through the sequence
  follow(loc) {
    const items = this.items();
    const it = items.find((x) => x.dataset.locator === loc);
    if (it) {
      items.forEach((x) => x.classList.toggle("adhoc-selected", x === it));
      items.forEach((x) => x.classList.toggle("adhoc-current", x === it));
      this.cursor = items.indexOf(it);
      this.selected = [loc];
      it.scrollIntoView({ block: "nearest" });
    }
    this.markVisited();
  }
  targets() { return this.selected.map((s) => parseLoc(s)); }
  renderAnnotations() { fillTags(this.doc()); }
  spec() {
    return { kind: this.kind, id: this.id, content: this.content, title: this._title, link: this.link, sequence: this.sequence, form: this.form, recipe: this.recipe };
  }
}

// -- the landing page ----------------------------------------------------------------------
// What this matter holds and what state it's in, so the user sees what they
// can ask for. Work isn't started here: a suggestion clicked is "this", for
// the user to ask their agent for, and the only thing that opens is a document.

// Picking a suggestion (or a production, a file) makes it "this": nothing is copied or typed for
// the user, who asks their agent for "this" in their own words. It is so until they turn to a pane.
function pickThis(layer, mark = markPicked) {
  dropPicked();
  adhoc.picked = { layer, clear: () => mark(false) };
  mark(true);
  statusSoon();
}
function dropPicked() {
  const p = adhoc.picked;
  if (!p) return;
  adhoc.picked = null;
  p.clear();
  statusSoon();
}
const pickKey = (l) => [l.what, l.ask || l.path || l.name].join(" ");
const isPicked = (l) => !!adhoc.picked && pickKey(adhoc.picked.layer) === pickKey(l);
function markPicked() {
  for (const e of document.querySelectorAll("[data-pick]")) e.setAttribute("aria-current", String(!!adhoc.picked && e.dataset.pick === pickKey(adhoc.picked.layer)));
}
// what an element that picks something needs: drawn again, it is still marked
const picks = (layer) => ({ "data-pick": pickKey(layer), "aria-current": String(isPicked(layer)) });
const suggestion = (ask) => ({ what: "suggestion", ask });
function suggest(ask) {
  pickThis(suggestion(ask));
  toast("Selected. Ask your agent for “this”.");
}
const plural = (n, one, many = one + "s") => `${n.toLocaleString()} ${n === 1 ? one : many}`;
function fmtDate(d) {
  if (!d) return "";
  const t = new Date(d.length === 10 ? d + "T00:00:00Z" : d);
  return isNaN(t) ? d : t.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric", timeZone: d.length === 10 ? "UTC" : undefined });
}
function fmtAgo(secs) {
  if (!secs) return "";
  const s = Date.now() / 1000 - secs;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return fmtDate(new Date(secs * 1000).toISOString());
}

class HomePane {
  constructor(id) {
    this.id = id; this.kind = "home"; this.link = null;
    this.selected = []; this.cursor = -1; this.data = null; this.raw = "";
    this.root = el("section", { class: "pane", "data-pane": id });
    this.head = el("div", { class: "pane-head" }, el("span", { class: "pane-title" }, "Overview"),
      el("span", { class: "status" }, "You can ask your agent about the things listed below."));
    this.body = el("div", { class: "pane-body home" });
    this.root.append(this.head, this.body);
    this.refresh();
    this.timer = setInterval(() => { if (this.root.isConnected && this.root.offsetParent) this.refresh(); }, 3000);
  }
  title() { return "Overview"; }
  state() { return { id: this.id, kind: "home", selection: [] }; }
  thisLayers() { return [{ what: "overview", pane: this.id }]; }
  spec() { return { kind: "home", id: this.id }; }
  items() { return []; }
  move() {}
  targets() { return []; }
  async refresh() {
    let raw;
    try { raw = await fetch("/api/overview").then((r) => r.text()); } catch { return; }
    if (raw === this.raw) return;
    this.raw = raw;
    try { this.data = JSON.parse(raw); } catch { return; }
    const top = this.body.scrollTop;
    this.render();
    this.body.scrollTop = top;
  }

  // a suggestion the user can pick, and ask their agent for "this"
  ask(text, cls = "") { return el("button", { class: "ask " + cls, title: "Select it, then ask your agent for “this”", ...picks(suggestion(text)), onclick: () => suggest(text) }, text); }
  // a row: opens a document, or is picked (what)
  row(main, side, action, title, what = null) {
    return el("li", { class: "row", tabindex: "0", title, ...(what ? picks(what) : {}), onclick: action, onkeydown: (ev) => { if (ev.key === "Enter") { ev.stopPropagation(); action(); } } },
      el("span", { class: "main" }, main), el("span", { class: "side" }, side));
  }
  section(name, count, ...kids) {
    return el("section", { class: "card" }, el("h2", {}, name, count !== null ? el("span", { class: "count" }, count.toLocaleString()) : ""), ...kids);
  }
  empty(text, ask) { return el("div", { class: "empty" }, el("p", {}, text), ask ? this.ask(ask) : ""); }
  // a section with nothing in it yet: not a card of its own but a line in "Not started yet", so a
  // new matter's overview isn't a wall of explanations (#96)
  later(name, what, ask) { return { later: true, name, what, ask }; }
  more(n, shown, what, ask, whats = what + "s") {
    return n > shown ? el("p", { class: "more" }, `${plural(n - shown, "more " + what, "more " + whats)} · `, el("a", { ...picks(suggestion(ask)), onclick: () => suggest(ask) }, "ask your agent for them")) : "";
  }

  render() {
    const o = this.data, d = o.documents, ann = o.annotations;
    const lede = d.total
      ? `${plural(d.total, "document")}` +
        (d.custodians.length ? ` from ${plural(d.custodians.filter((c) => c.name !== "(none)").length || d.custodians.length, "custodian")}` : "") +
        (d.first_date ? `, ${fmtDate(d.first_date)} to ${fmtDate(d.last_date)}` : "") + "."
      : "No documents yet.";
    const intro = el("header", { class: "home-intro" },
      el("h1", {}, o.matter || "This matter"),
      el("p", { class: "lede" }, lede),
      d.total ? el("div", { class: "asks" }, el("span", { class: "label" }, "Pick one, then ask your agent for “this”:"),
        this.ask("What is this matter about?"),
        this.ask("What are the key events, in order?"),
        this.ask("Which documents matter most, and why?"),
        el("button", { class: "ask opens", title: "The kinds of report your agent can build, to choose from",
                       onclick: () => openPane("gallery", "all", this) }, "Browse the report gallery")) : "");

    const all = [this.documents(d), this.entities(o.entities, d), this.people(o.people, d), this.pages(o.pages), this.lists(o.lists), this.maps(o.maps || []), this.published(o.published),
                 this.tags(ann), this.productions(o.productions, o.exhibits)].filter(Boolean);
    const later = all.filter((c) => c.later), cards = all.filter((c) => !c.later);
    if (later.length) cards.push(el("section", { class: "card later" }, el("h2", {}, "Not started yet"),
      el("ul", { class: "rows" }, ...later.map((x) => this.row(x.name, x.what, () => suggest(x.ask), "Select: " + x.ask, suggestion(x.ask))))));
    this.body.replaceChildren(intro, el("div", { class: "cards" }, ...cards));
  }

  documents(d) {
    if (!d.total) return this.section("Documents", 0,
      this.empty("Documents are added on your computer with adhoc ingest (your agent can't add or remove them). Once they're in, they show up here."));
    const state = [];
    if (d.attachments) state.push(`${plural(d.attachments, "attachment")} among them`);
    if (d.no_text) state.push(`${plural(d.no_text, "document")} without text yet, so searches don't reach ${d.no_text === 1 ? "it" : "them"}`);
    if (d.withdrawn) state.push(`${plural(d.withdrawn, "document")} withdrawn`);
    const breakdown = (label, rows, ask) => rows.length ? el("div", { class: "breakdown" }, el("span", { class: "label" }, label),
      ...rows.slice(0, HOME_TALLIES).map((r) => el("button", { class: "tally", title: "Open these documents as a list", onclick: () => ask(r.name) }, r.name, el("b", {}, r.n.toLocaleString()))),
      rows.length > HOME_TALLIES ? el("span", { class: "muted" }, `+${rows.length - HOME_TALLIES}`) : "") : "";
    return this.section("Documents", d.total,
      breakdown("By kind", d.kinds, (k) => openPane("docs", "kind:" + k, this)),
      breakdown("By custodian", d.custodians.filter((c) => c.name !== "(none)"), (c) => openPane("docs", "custodian:" + c, this)),
      state.length ? el("p", { class: "muted" }, state.join(" · ") + ".") : "",
      el("h3", {}, "Added most recently"),
      el("ul", { class: "rows" }, ...d.recent.slice(0, RECENT_ROWS).map((r) => this.row(r.subject || r.name || short(r.doc),
        [r.kind, r.custodian, fmtDate(r.date)].filter(Boolean).join(" · "),
        () => openFromPane(this, "doc:" + r.doc, true), r.name || ""))),
      d.total - d.attachments > Math.min(d.recent.length, RECENT_ROWS)
        ? el("p", { class: "more" }, `${plural(d.total - d.attachments - Math.min(d.recent.length, RECENT_ROWS), "more document")} · `,
             el("a", { onclick: () => openPane("docs", "all", this) }, "open them all, by date")) : "");
  }

  entities(e, d) {
    // names not on the list: one quiet line, the most mentioned of them links to their documents
    const top = e.top_suggested.slice(0, 3).map((x) => el("a", { onclick: () => openPane("search", x.name, this),
      title: `The ${plural(x.docs, "document")} that mention ${x.name}` }, x.name));
    const sugg = e.suggested ? el("p", { class: "muted", title: "They have dotted underlines in a document" },
      `${e.total ? "" : "None listed yet. "}${plural(e.suggested, "name")} in the documents ${e.suggested === 1 ? "isn't" : "aren't"} on the list` +
        (top.length ? ", most often " : "."),
      ...top.flatMap((a, i) => [a, i < top.length - 2 ? ", " : i === top.length - 2 ? " and " : "."])) : "";
    if (!e.total && !e.suggested) return this.later("Entities", "the people, companies and terms that matter, with what each is",
      d.total ? "Who are the main people and companies? Add them to the entity list." : "What is the entity list for?");
    if (!e.total) return this.section("Entities", 0, sugg,
      this.ask("Who are the main people and companies? Add them to the entity list.", "small"));
    return this.section("Entities", e.total,
      el("ul", { class: "rows ent-rows" }, ...e.known.slice(0, RECENT_ROWS).map((x) => this.row(x.name, x.summary || x.kind || "",
        () => openPane("about", "entity:" + x.entity, this, ["--by", adhoc.user]),
        `Explore ${x.name} in a map` + (x.summary ? `: ${x.summary}` : "")))),
      this.more(e.total, Math.min(e.known.length, RECENT_ROWS), "entity", "Show me the whole entity list", "entities"),
      sugg);
  }

  people(p, d) {
    if (!p.total) return d.total ? this.later("People", "no email headers to take names from; your agent can find them in the text",
      "Who are the people in these documents, and what are their roles?") : null;
    return this.section("Email correspondents", p.total,
      el("ul", { class: "rows" }, ...p.top.slice(0, RECENT_ROWS).map((x) => this.row(x.name || x.address, plural(x.emails, "email"),
        () => openPane("about", "person:" + x.address, this, ["--by", adhoc.user]), `Explore ${x.address} in a map`))),
      this.more(p.total, Math.min(p.top.length, RECENT_ROWS), "person", "List everyone in the email headers", "people"),
      this.ask("Make a cast of characters", "small"));
  }

  pages(pages) {
    if (!pages.length) return this.later("Pages", "memos and chronologies, every quotation checked",
      "Write a chronology of the key events, quoting the documents");
    return this.section("Pages", pages.length,
      el("ul", { class: "rows" }, ...pages.slice(0, RECENT_ROWS).map((x) => this.row(x.title || x.file,
        [x.refs ? plural(x.refs, "quotation") : "", fmtAgo(x.modified)].filter(Boolean).join(" · "),
        () => openPane("page", "workspace/" + x.file, this), x.file))),
      this.more(pages.length, RECENT_ROWS, "page", "List the pages in the workspace"),
      this.ask("Draft a memo", "small"));
  }

  lists(lists) {
    if (!lists.length) return this.later("Lists", "documents your agent found for a question, to step through",
      "Which documents show what happened, and in what order? Give me a key set.");
    return this.section("Lists", lists.length,
      el("ul", { class: "rows" }, ...lists.slice(0, RECENT_ROWS).map((x) => this.row(x.title || x.question || x.file,
        [x.key_set ? "key set" : "", plural(x.items, "item"), fmtAgo(x.modified)].filter(Boolean).join(" · "),
        () => openPane("list", "workspace/" + x.file, this), x.question || x.query || x.file))),
      this.more(lists.length, RECENT_ROWS, "list", "List the saved lists and key sets"));
  }

  // explore maps (docs/EXPLORE.md): a click opens one at its lobby
  maps(maps) {
    if (!maps.length) return this.later("Maps", "a map to explore the documents from, room by room",
      "Make me an explore map");
    return this.section("Maps", maps.length,
      el("ul", { class: "rows" }, ...maps.slice(0, RECENT_ROWS).map((x) => this.row(x.title || x.name,
        [plural(x.rooms, "room"), fmtAgo(x.modified)].filter(Boolean).join(" · "),
        () => openPane("map", x.name, this), x.name))),
      this.more(maps.length, RECENT_ROWS, "map", "List the explore maps"));
  }

  // work product published from any installation of this matter (docs/SYNC.md)
  published(p) {
    if (!p) return "";
    const items = [...p.pages.map((x) => ({ ...x, what: "page" })), ...p.lists.map((x) => ({ ...x, what: "list" }))]
      .sort((a, b) => b.modified - a.modified);
    if (!items.length) return this.later("Published", "pages and lists shared with the rest of the team",
      "Publish the chronology so the rest of the team has it");
    return this.section("Published", items.length,
      el("ul", { class: "rows" }, ...items.slice(0, RECENT_ROWS).map((x) => this.row(x.title || x.question || x.file,
        [x.what === "page" && x.refs ? plural(x.refs, "quotation") : x.what === "list" ? plural(x.items, "item") : "", fmtAgo(x.modified)]
          .filter(Boolean).join(" · "),
        () => openPane(x.what, "work/" + x.file, this), "work/" + x.file))),
      p.forks ? el("p", { class: "muted" }, `${plural(p.forks, "item")} revised on two installations at once. `,
        el("a", { ...picks(suggestion(FORKS_ASK)), onclick: () => suggest(FORKS_ASK) }, "Ask your agent to compare them")) : "",
      this.more(items.length, RECENT_ROWS, "item", "List the published work"));
  }

  tags(a) {
    const notes = a.notes ? el("p", { class: "muted" }, `${plural(a.threads, "note")}${a.notes > a.threads ? ` (${plural(a.notes - a.threads, "reply", "replies")})` : ""}.`) : "";
    if (!a.tags.length && !a.notes) return this.later("Tags", "review calls: hot, responsive, privileged…",
      "Set up review tags: hot, responsive, not responsive");
    if (!a.tags.length) return this.section("Notes", a.threads, notes,
      ...a.recent_notes.slice(0, 2).map((n) => this.noteQuote(n)));
    return this.section("Tags", a.tags.length,
      el("ul", { class: "rows" }, ...a.tags.map((t) => this.row(
        el("span", {}, el("span", { class: "swatch", style: t.color ? `background:${t.color}` : "" }), t.tag, t.hotkey ? el("kbd", {}, t.hotkey) : ""),
        t.by_user + t.by_claude ? `on ${t.by_user + t.by_claude}` + (t.by_claude ? ` (${t.by_claude} by your agent)` : "") : "not used yet",
        () => openPane("tagged", t.tag, this), t.description || ""))),
      notes,
      ...a.recent_notes.slice(0, 2).map((n) => this.noteQuote(n)));
  }
  noteQuote(n) {
    return el("blockquote", { class: "note", title: "Open the document", onclick: () => openFromPane(this, "doc:" + n.doc, true) },
      el("span", { class: "who" }, `${n.by === adhoc.user ? "You" : String(n.by || "").startsWith("user:") ? n.by.slice(5) : "Your agent"} · ${fmtDate(n.at)}`), String(n.body || "").slice(0, 200));
  }

  productions(prods, exhibits) {
    const n = prods.length + exhibits.length;
    if (!n) return this.later("Productions", "Bates-stamped productions and deposition exhibits",
      "Prepare a production of the documents tagged responsive");
    // clicked, one is "this": summarize this, show me this
    const row = (what, x, side) => {
      const layer = { what, name: x.name, documents: x.documents };
      return this.row(x.name, side, () => pickThis(layer), "Select it, then ask your agent about “this”", layer);
    };
    const rows = [...prods.map((x) => row("production", x, `production · ${plural(x.documents, "document")}`)),
                  ...exhibits.map((x) => row("exhibits", x, `exhibits · ${plural(x.documents, "exhibit")}`))];
    return this.section("Productions and exhibits", n, el("ul", { class: "rows" }, ...rows));
  }
}
// few rows and tallies per card: the overview is a first look, and Claude gives the rest on asking
const RECENT_ROWS = 5, HOME_TALLIES = 5;
const FORKS_ASK = "Which published work has forks? Show me the differences.";
function openHome() {
  const h = adhoc.panes.find((p) => p.kind === "home") || addPane(new HomePane(newPaneId()), true);
  focus(h.id);
  return h;
}

// -- loose files ----------------------------------------------------------------------------
// Files the user hands Claude, and files Claude hands back, that aren't
// discovery documents: plain files in the workspace (files.rs). The user
// drops them on any window (on the terminal, their paths are typed at the
// prompt too) or chooses them here; Claude hands files back with `view
// deliver`. The host copies in and saves out; this pane lists both folders.

const filesWaiting = new Map();
let filesSeq = 0;
function filesRequest(msg) {
  const id = ++filesSeq;
  return new Promise((res) => { filesWaiting.set(id, res); post({ ...msg, id }); });
}
adhoc.filesDone = (id, result) => { const res = filesWaiting.get(id); filesWaiting.delete(id); res?.(downloaded(result)); };

const FILE_KINDS = {
  uploads: { title: "For your agent", from: "you",
             empty: "Nothing yet. Drop files anywhere in the viewer, or on your agent's terminal, to hand them to your agent." },
  "from-claude": { title: "From your agent", from: "your agent",
                   empty: "Nothing yet. When your agent makes a file for you (a draft, a spreadsheet), it appears here to save." },
};
// how a path is typed at a shell-like prompt: quoted if it needs to be
const quotePath = (p) => /^[\w@%+=:,./-]+$/.test(p) ? p : "'" + p.replace(/'/g, "'\\''") + "'";

class FilesPane {
  constructor(id) {
    this.id = id; this.kind = "files"; this.link = null; this.selected = []; this.cursor = -1;
    this.data = null; this.raw = ""; this.fresh = new Set();
    this.root = el("section", { class: "pane", "data-pane": id });
    this.head = el("div", { class: "pane-head" }, el("span", { class: "pane-title" }, "Files"),
      el("span", { class: "status" }, "Loose files: not discovery documents"));
    this.body = el("div", { class: "pane-body files" });
    this.root.append(this.head, this.body);
    this.refresh();
    this.timer = setInterval(() => { if (this.root.isConnected && this.root.offsetParent) this.refresh(); }, 2000);
  }
  title() { return "Files"; }
  state() {
    const names = (k) => (this.data?.[k] || []).map((x) => x.name);
    return { id: this.id, kind: "files", selection: [], uploads: names("uploads"), from_claude: names("from-claude") };
  }
  spec() { return { kind: "files", id: this.id }; }
  items() { return []; }
  move() {}
  targets() { return []; }
  // just added: shown marked for a while
  flash(names) {
    for (const n of names) this.fresh.add(n);
    this.raw = "";
    this.refresh();
    setTimeout(() => { for (const n of names) this.fresh.delete(n); this.raw = ""; this.refresh(); }, 6000);
  }
  async refresh() {
    let raw;
    try { raw = await fetch("/api/files").then((r) => r.text()); } catch { return; }
    if (raw === this.raw) return;
    this.raw = raw;
    try { this.data = JSON.parse(raw); } catch { return; }
    const top = this.body.scrollTop;
    this.render();
    this.body.scrollTop = top;
    changed();
  }
  async act(op, kind, name) {
    const r = await filesRequest({ type: "files-act", op, kind, name });
    if (r.error) return toast(r.error);
    if (op === "save") toast(savedTo(r));
    this.raw = ""; this.refresh();
  }
  async pick(folders = false) {
    const r = await filesRequest({ type: "files-pick", folders });
    filesAdded(r, null, this);
  }
  render() {
    const o = this.data;
    const warn = el("div", { class: "files-warn", role: "note" },
      el("strong", {}, "These are not discovery documents. "),
      "They aren't ingested or numbered, have no document IDs, aren't searched, synced or tracked, and your agent can read, change or delete them. " +
      "To make one part of the record, ingest it on the host (adhoc ingest).");
    const add = el("div", { class: "files-add" },
      el("button", { class: "primary", onclick: () => this.pick(false) }, "Add files…"),
      el("button", { onclick: () => this.pick(true) }, "Add a folder…"),
      el("span", { class: "hint" }, "or drop them anywhere in the viewer. Dropped on your agent's terminal, their paths are typed at its prompt."));
    const section = (kind) => {
      const k = FILE_KINDS[kind], rows = o[kind] || [];
      const head = el("h2", {}, k.title, el("span", { class: "count" }, String(rows.length)),
        el("button", { class: "link", title: "Open this folder in the file manager", onclick: () => this.act("reveal", kind, "") }, "Show folder"));
      if (!rows.length) return el("section", { class: "card" }, head, el("p", { class: "empty" }, k.empty));
      return el("section", { class: "card" }, head, el("ul", { class: "rows files-rows" }, ...rows.map((x) => {
        const meta = [x.files != null ? plural(x.files, "file") + " · " : "", fmtSize(x.size), " · ", fmtAgo(x.modified)].join("");
        // clicked, it is "this" (unless its text is being selected)
        const file = { what: "file", name: x.name, path: x.path };
        const pick = (ev) => { if (!ev.target.closest("button") && getSelection().isCollapsed) pickThis(file); };
        return el("li", { class: "row" + (this.fresh.has(x.name) ? " fresh" : ""), tabindex: "0", title: "Select it, then ask your agent about “this”", ...picks(file),
                          onclick: pick, onkeydown: (ev) => { if (ev.key === "Enter" && ev.target === ev.currentTarget) { ev.stopPropagation(); pickThis(file); } } },
          el("span", { class: "main" },
            el("span", { class: "fname" }, (x.files != null ? "📁 " : "") + x.name),
            x.note ? el("span", { class: "fnote" }, x.note) : "",
            el("code", { class: "fpath", title: "Where your agent finds it" }, x.path)),
          el("span", { class: "side" }, meta),
          el("span", { class: "acts" },
            el("button", { title: "Save a copy to your Downloads folder", onclick: () => this.act("save", kind, x.name) }, "Save to Downloads"),
            el("button", { class: "danger", title: "Delete it from the workspace (click twice)", onclick: (ev) => {
              // a second click within a few seconds deletes: no dialog to get in the way
              const b = ev.currentTarget;
              if (b.dataset.armed) return this.act("remove", kind, x.name);
              b.dataset.armed = "1"; b.textContent = "Delete it?";
              setTimeout(() => { delete b.dataset.armed; b.textContent = "Remove"; }, 3000);
            } }, "Remove")));
      })));
    };
    this.body.replaceChildren(warn, add, el("div", { class: "cards" }, section("uploads"), section("from-claude")));
  }
}
// -- what to file under an issue, suggested by an agent (suggest.py) --------------------------------
// From the issue menu. Claude Sonnet reads what can be filed (entities, links, notes, tags, bundles) and
// suggests what bears on the issue, each with why; the user takes or leaves each. Taking one files it as
// the user's own. What they turn down is remembered here and not suggested again.
const SKIP_KEY = (f) => "adhoc.suggest-skip." + f;
const SKIPPED = new Map();       // issue -> what the user turned down (also in localStorage, where it can be kept)
function skipped(f) {
  if (!SKIPPED.has(f)) {
    let kept = [];
    try { kept = JSON.parse(localStorage.getItem(SKIP_KEY(f)) || "[]"); } catch {}
    SKIPPED.set(f, new Set(Array.isArray(kept) ? kept : []));
  }
  return SKIPPED.get(f);
}
class SuggestPane {
  constructor(id, facet) {
    this.id = id; this.kind = "suggest"; this.facet = facet; this.link = null; this.selected = []; this.cursor = -1;
    this.data = null; this.job = null; this.key = null; this.text = ""; this.error = "";
    this.more = false;            // the related suggestions shown, not folded
    this.root = el("section", { class: "pane", "data-pane": id });
    this.head = el("div", { class: "pane-head" });
    this.body = el("div", { class: "pane-body suggest" });
    this.root.append(this.head, this.body);
    this.load(true);
  }
  title() { return "File under " + this.facet; }
  state() {
    return { id: this.id, kind: "suggest", facet: this.facet, selection: [], busy: !!this.job,
             suggestions: this.rows().map((r) => ({ item: r.item, label: r.label, why: r.why, tier: r.tier, filed: this.filed(r) })) };
  }
  spec() { return { kind: "suggest", id: this.id, facet: this.facet }; }
  items() { return []; }
  move() {}
  targets() { return []; }
  async load(startIfNone = false) {
    try { this.data = await fetch("/api/suggestions?facet=" + encodeURIComponent(this.facet)).then((r) => r.json()); } catch { this.data = {}; }
    if (startIfNone && !this.data.suggestions) return this.start();
    this.render();
  }
  start() {
    if (this.job) return;
    this.job = "starting"; this.text = "starting"; this.error = "";
    post({ type: "worker-start", pane: this.id, task: "suggest", facet: this.facet, skip: [...skipped(this.facet)] });
    this.render();
  }
  started(r) {
    if (r.error) { this.job = null; this.error = r.error; }
    else { this.key = r.queued || r.started || r.running; this.job = r.queued ? "queued" : "running"; if (r.queued) this.text = "waiting for a free agent"; }
    this.render();
  }
  event(ev) {
    if (ev.type === "start") this.text = "starting";
    else if (ev.type === "progress" && ev.step === "reading") this.text = `reading ${plural(ev.items, "thing")} that could be filed`;
    else if (ev.type === "error") this.error = ev.error;
    else if (ev.type === "done") { this.job = null; if (ev.state === "done") return this.load(); }
    else if (ev.type === "exit") { this.job = null; if (ev.code && !this.error) this.error = ev.stderr || "it stopped"; }
    this.render();
  }
  rows() { const skip = skipped(this.facet); return (this.data?.suggestions || []).filter((r) => !skip.has(r.key)); }
  filed(r) { return (adhoc.annotations.filed || []).some((f) => f.facet === this.facet && itemKey(f.item) === r.key); }
  exists(r) {
    const A = adhoc.annotations, [k, v] = Object.entries(r.item)[0];
    const list = { entity: A.entities, link: A.links, note: A.notes, tag: A.definitions, bundle: A.bundles }[k] || [];
    return list.some((x) => x[k] === v);
  }
  async file(rs) {
    for (const r of rs) if (!this.filed(r) && this.exists(r)) await annotate({ op: "file", facet: this.facet, item: r.item });
    this.render();
  }
  async unfile(r) { await annotate({ op: "unfile", facet: this.facet, item: r.item }); this.render(); }
  skip(r) {
    const s = skipped(this.facet); s.add(r.key);
    try { localStorage.setItem(SKIP_KEY(this.facet), JSON.stringify([...s])); } catch {}
    this.render();
  }
  render() {
    const f = (adhoc.annotations.facets || []).find((x) => x.facet === this.facet);
    const rows = this.rows().filter((r) => this.exists(r));
    // what the issue turns on, shown; what only bears on it, folded below
    const central = rows.filter((r) => r.tier !== "related"), related = rows.filter((r) => r.tier === "related");
    const open = central.filter((r) => !this.filed(r));
    const busy = !!this.job;
    // drawn again only if something shown changed: a redraw under the pointer can swallow a click
    const sig = JSON.stringify([f?.description, rows.map((r) => [r.key, this.filed(r)]), busy, this.text, this.error, this.data?.at, this.data?.note, this.more]);
    if (sig === this.sig) return;
    this.sig = sig;
    this.head.replaceChildren(el("span", { class: "pane-title" }, "What to file under “" + this.facet + "”"),
      el("span", { class: "status" }, f?.description || ""),
      el("span", { class: "grow" }),
      ...(open.length && !busy ? [el("button", { class: "primary", title: "File every central suggestion not filed yet (not the related ones)", onclick: () => this.file(open) }, `File all ${open.length} central`)] : []),
      busy ? el("button", { onclick: () => this.key && post({ type: "worker-stop", pane: this.id, key: this.key }) }, "Stop")
           : el("button", { title: "Ask again: what you turned down isn't suggested", onclick: () => this.start() }, this.data?.suggestions ? "Suggest again" : "Suggest"));
    const kids = [];
    if (!f) kids.push(el("p", { class: "empty" }, "There is no issue “" + this.facet + "” any more."));
    if (busy) kids.push(el("div", { class: "sg-busy" }, "An agent is looking: " + this.text + "…"));
    if (this.error) kids.push(el("div", { class: "sg-error" }, "The agent couldn't: " + this.error));
    if (this.data?.note) kids.push(el("p", { class: "sg-note" }, this.data.note));
    if (this.data?.suggestions && !rows.length && !busy) kids.push(el("p", { class: "empty" }, "Nothing more to suggest."));
    const KIND = { entity: "name", link: "link", note: "note", tag: "tag", bundle: "bundle" };
    const row = (r) => {
      const done = this.filed(r);
      return el("li", { class: "row sg" + (done ? " filed" : "") },
        el("span", { class: "sg-kind" }, KIND[r.kind] || r.kind),
        el("span", { class: "main" }, el("span", { class: "sg-label" }, r.label || r.key),
          r.detail ? el("span", { class: "sg-detail" }, r.detail) : "",
          el("span", { class: "sg-why" }, r.why || "")),
        el("span", { class: "acts" }, ...(done
          ? [el("span", { class: "sg-done" }, "filed ✓"), el("button", { title: "Take it off the issue", onclick: () => this.unfile(r) }, "Undo")]
          : [el("button", { class: "primary", onclick: () => this.file([r]) }, "File it"),
             el("button", { title: "Not under this issue: it won't be suggested again", onclick: () => this.skip(r) }, "Not this")])));
    };
    if (central.length) kids.push(el("h3", { class: "sg-h", title: "What the agent says the issue turns on" }, `Central · ${central.length}`),
      el("ul", { class: "rows sg-rows" }, ...central.map(row)));
    else if (related.length) kids.push(el("p", { class: "sg-note" }, "Nothing the issue turns on, the agent says: only things that bear on it."));
    if (related.length) {
      const filedHere = related.filter((r) => this.filed(r)).length;
      kids.push(el("button", { class: "sg-more", "aria-expanded": String(this.more), onclick: () => { this.more = !this.more; this.render(); } },
        (this.more ? "▾ " : "▸ ") + `Related · ${related.length}`, el("span", { class: "hint" },
          " — bears on the issue, but it doesn't turn on these" + (filedHere ? ` · ${filedHere} filed` : ""))));
      if (this.more) kids.push(el("ul", { class: "rows sg-rows related" }, ...related.map(row)));
    }
    if (this.data?.at) kids.push(el("p", { class: "hint" }, `Suggested by an agent${this.data.looked_at ? `, from ${plural(this.data.looked_at, "thing")} not filed yet` : ""}, ${shortDate(this.data.at)}. Its reasons are its own words. Filing is yours.`));
    this.body.replaceChildren(...kids);
  }
}
function openSuggest(facet) {
  const open = adhoc.panes.find((p) => p.kind === "suggest" && p.facet === facet);
  if (open) { reveal(open.id); focus(open.id); return open; }
  return addPane(new SuggestPane(newPaneId(), facet), true);
}

function openFiles(focusIt = true) {
  const f = adhoc.panes.find((p) => p.kind === "files") || addPane(new FilesPane(newPaneId()), focusIt);
  if (focusIt) focus(f.id);
  return f;
}
// what came of copying files in: say so, mark them in the Files pane
function filesAdded(r, into, filesPane) {
  for (const e of r.errors || []) toast("Not added: " + e);
  const added = r.added || [];
  if (!added.length) return;
  const what = added.length === 1 ? added[0].name : plural(added.length, "item");
  if (into === "chat") {
    window.adhocChat.paste(added.map((x) => x.path));
    toast(`Handed OpenCode ${what} (in /matter/workspace/files/uploads). Not a discovery document.`);
    adhoc.panes.find((p) => p.kind === "files")?.flash(added.map((x) => x.name));
  } else if (into === "term") {
    window.adhocTerm.paste(added.map((x) => quotePath(x.path)).join(" ") + " ");
    window.adhocTerm.focus();
    toast(`Handed your agent ${what} (in /matter/workspace/files/uploads). Not a discovery document.`);
    adhoc.panes.find((p) => p.kind === "files")?.flash(added.map((x) => x.name));
  } else {
    (filesPane || openFiles()).flash(added.map((x) => x.name));
    toast(`Handed your agent ${what}. Tell your agent what to do with ${added.length === 1 ? "it" : "them"}.`);
  }
}
// Files dragged over the window, from outside (the host sees them over any frame)
// (the veil ignores the pointer, so what's under it is what the files land on)
const overTerminal = (x, y) => !!window.adhocTerm?.term && !!document.elementFromPoint(x, y)?.closest("#dock");
const overChat = (x, y) => !!window.adhocChat?.active && !!document.elementFromPoint(x, y)?.closest("#dock");
const overAgent = (x, y) => overTerminal(x, y) || overChat(x, y);
adhoc.dragging = (d) => {
  $("#drop-veil").hidden = !d.over;
  $("#drop-veil").classList.toggle("term", d.over && overAgent(d.x, d.y));
};
adhoc.dropped = (at, r) => {
  $("#drop-veil").hidden = true;
  filesAdded(r, overChat(at.x, at.y) ? "chat" : overTerminal(at.x, at.y) ? "term" : null, null);
};
$("#menu-btn").addEventListener("click", (ev) => showMenu(ev.currentTarget, [
  { label: "⌂ Overview", hint: "H", onclick: () => openHome() },
  { label: "Files: hand your agent files", hint: "or drop them", onclick: () => openFiles() },
  { label: "Usage of the API", hint: "agents, OpenCode", onclick: () => usagePane() },
  "-",
  { label: "Move this pane to a new window", hint: "W", disabled: !focusedPane(), onclick: () => focusedPane() && post({ type: "tearoff", pane: focusedPane().id }) },
  { label: "Keys", hint: "?", onclick: () => onKey({ key: "?", target: document.body, preventDefault() {} }) },
], "left"));

// Open a locator from a pane. A list's preview follows it (its linked pane);
// anything else opens beside the pane, as a new tab among the documents it has
// opened, or in the tab already showing that document.
// Tags and notes copied from a document a replacement volume superseded (docs/RECEIVED.md)
function carriedNote(c) {
  const whose = c.by && c.by !== adhoc.user ? ` (${c.by}'s)` : "";
  return `Carried over${whose} from the version this document replaced` + (c.reason ? ` (${c.reason}). ` : ". ") +
    "It was about that version, and may not reflect what changed in this one" +
    (c.unplaced ? "; the passage it was on isn't in this version, so it is on the whole document." : ".");
}
async function confirmCarried(req, what) {
  if (!confirm(`Keep ${what}? It was carried over from the version this document replaced. Confirm once you've checked it still holds here.`)) return;
  await annotate({ op: "confirm-carried", ...req });
}

// mode: a link's data-mode (a page's "check against the page image" marker asks for "page")
function openFromPane(p, loc, newIfUnlinked, forceNew = false, mode = undefined) {
  const opts = { source: "pane", ...(mode ? { mode } : {}) };
  if (!forceNew && paneExists(p.link) && !pane(p.link)) return callPane(p.link, "open", loc, opts);
  let target = !forceNew && p.link && pane(p.link);
  if (!target && !forceNew) {
    let doc = null; try { doc = parseLoc(loc).doc; } catch {}
    const path = pathTo(p.id) || [];
    const parent = path[path.length - 2];
    const beside = parent?.type === "split" ? parent.children[parent.children.indexOf(path[path.length - 1]) + 1] : null;
    target = beside ? leaves(beside).map(pane).find((x) => x?.kind === "document" && x.info?.doc === doc) : null;
  }
  if (!target) target = addPane(new DocumentPane(newPaneId()), true, { beside: p.id });
  reveal(target.id);
  target.open(loc, opts);
}

// -- shown in the chat (#129) ------------------------------------------------------------------
// The agent's `view list|timeline|graph|pane --inline` (view.py: save_inline): chat.js asks the host
// for the content and puts what this draws in the conversation, where the command ran. A click on a
// row or a reference opens the document in a pane (one pane for the chat's, reused); "Open as a pane"
// puts the whole thing among the panes, for more room or to keep it.
const INLINE_KIND = { list: "List", timeline: "Timeline", graph: "Diagram", page: "Page", gallery: "Gallery", custom: "Page" };
let chatDocPane = null;
function openFromChat(loc) {
  let p = pane(chatDocPane);
  if (!p || p.kind !== "document") { p = addPane(new DocumentPane(newPaneId()), true); chatDocPane = p.id; }
  focus(p.id);
  p.open(loc, { source: "pane" });
}
adhoc.inlineElement = (spec) => {
  const frame = el("iframe", { class: "ci-frame", title: spec.title || spec.kind });
  const box = el("div", { class: "chat-inline" },
    el("div", { class: "ci-head" },
      el("span", { class: "ci-kind" }, INLINE_KIND[spec.kind] || "Page"),
      el("span", { class: "ci-title" }, spec.title || ""),
      el("button", { class: "ci-open", title: "Open it among the panes, with more room",
                     onclick: () => commands.pane({ kind: spec.kind, content: spec.content, title: spec.title,
                                                    sequence: spec.sequence || null, source: spec.source || null }) },
         "Open as a pane")),
    frame);
  const fit = () => {
    const d = frame.contentDocument;
    if (!d?.documentElement) return;
    frame.style.height = Math.min(440, Math.max(80, d.documentElement.scrollHeight + 2)) + "px";
  };
  frame.addEventListener("load", () => {
    themeFrame(frame);
    const d = frame.contentDocument;
    if (!d?.body) return;
    d.body.classList.add("inline");
    // the title is in the header above: not again as the page's own first heading
    const h = d.body.querySelector("h1, h2");          // a list's is an h2 (view.py: list_html)
    if (h && spec.title && h.textContent.trim() === String(spec.title).trim()) h.hidden = true;
    timelineOrient(d);
    fillAttributes(d);
    d.addEventListener("keydown", onKey);
    d.addEventListener("click", (ev) => {
      const a = ev.target.closest("a[href]");
      if (a?.getAttribute("href").startsWith("loc:")) { ev.preventDefault(); return openFromChat(a.getAttribute("href").slice(4)); }
      const orient = ev.target.closest("[data-tl-orient]");
      if (orient) { prefSet("adhoc.timelineOrient", orient.dataset.tlOrient); timelineOrient(d); return setTimeout(fit, 50); }
      const card = ev.target.closest("[data-recipe]");         // the gallery: selected, as in a pane
      if (card) {
        return pickThis({ what: "recipe", ...recipeOf(card), in: "chat" }, (on) => { if (d.defaultView) markRecipe(d, on ? card : null); });
      }
      if (a && /^[a-z]+:/i.test(a.getAttribute("href"))) { ev.preventDefault(); return; }
      const item = ev.target.closest("[data-locator]");
      if (item && !ev.target.closest("input,select,textarea,button,label")) {
        for (const x of d.querySelectorAll("[data-locator].adhoc-current")) x.classList.remove("adhoc-current");
        item.classList.add("adhoc-current", "adhoc-visited");
        openFromChat(item.dataset.locator);
      }
    });
    fit();
    setTimeout(fit, 300);           // after fonts and images
  });
  frame.src = `/pane/${spec.content}/index.html`;
  return box;
};

// Declarative attributes in a pane's static HTML, carried out here.
async function fillAttributes(d) {
  for (const e of d.querySelectorAll("[data-text]")) {
    try {
      const r = await getJSON("/api/text?loc=" + encodeURIComponent(e.dataset.text));
      if (r.status === "broken") { e.textContent = "[broken: " + r.error + "]"; e.classList.add("adhoc-status-broken"); continue; }
      const mode = e.dataset.normalize;
      let t = r.text;
      if (mode !== "lines") t = t.replace(/\s+/g, " ");
      else e.style.whiteSpace = "pre-line";
      if (mode === "inline") t = t.replace(/[“”"]/g, (c) => (c === "“" ? "‘" : c === "”" ? "’" : "'"));
      e.textContent = t;           // as text, never as HTML
    } catch (err) { e.textContent = "[error]"; }
  }
  for (const e of d.querySelectorAll("[data-snippet]")) {
    try {
      const ctx = Number(e.dataset.context || 80);
      const r = await getJSON(`/api/text?context=${ctx}&loc=` + encodeURIComponent(e.dataset.snippet));
      if (r.status === "broken") { e.textContent = "[broken]"; continue; }
      const sq = (s) => s.replace(/\s+/g, " ");
      const mark = d.createElement("mark");
      mark.textContent = sq(r.text);
      e.classList.add("adhoc-snippet");
      e.replaceChildren(d.createTextNode("…" + sq(r.pre || "")), mark, d.createTextNode(sq(r.post || "") + "…"));
    } catch {}
  }
  for (const e of d.querySelectorAll("[data-status]")) {
    try {
      const r = await getJSON("/api/text?loc=" + encodeURIComponent(e.dataset.status));
      e.classList.toggle("adhoc-status-broken", r.status === "broken");
    } catch {}
  }
  fillTags(d);
}
function fillTags(d) {
  if (!d) return;
  const A = adhoc.annotations;
  const color = (t) => A.definitions.find((x) => x.tag === t)?.color || "#666";
  for (const e of d.querySelectorAll("[data-tags]")) {
    let doc; try { doc = parseLoc(e.dataset.tags).doc; } catch { continue; }
    const tags = [...new Set(A.tags.filter((t) => t.target.doc === doc).map((t) => t.tag))];
    e.replaceChildren(...tags.map((t) => { const s = d.createElement("span"); s.className = "adhoc-tagchip"; s.style.color = color(t); s.textContent = t; return s; }));
  }
  for (const e of d.querySelectorAll("[data-notes]")) {
    let doc; try { doc = parseLoc(e.dataset.notes).doc; } catch { continue; }
    const n = A.notes.filter((x) => x.target?.doc === doc).length;
    e.textContent = n ? String(n) : "";
  }
}

// -- an explore map's workers (workers.rs, worker.py) --------------------------------------------
// Jobs the user started from a map: an agent (Claude Haiku) doing one small thing for one room. They
// belong to the viewer, not a pane, so they carry on while the user walks, and their progress
// is shown wherever their map is.

const WORK = new Map();          // "map/room/task" -> {key, map, room, task, title, what, one, state, found, text, …}
                                 // (a date's job: "map/room/near:2026-02-24", one per day, #136)
// What a job looks for, "documents that mention Dana Okafor" (n = 1: "document that mentions …"), as the
// "…" that offers it says (data-work-what, data-work-one: explore.py's work_words); "documents" if unknown.
const workWhat = (w, n) => (n === 1 ? w?.one : w?.what) || (n === 1 ? "document" : "documents");
const workKey = (map, room, task, date = null) => `${map}/${room}/${task}${date ? ":" + date : ""}`;
// A date on a room's timeline, handed to a worker (task "near"): what it looks for, and the date it needs
const dayWords = (d) => new Date(d + "T12:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
function nearWork(el) {
  const { from, until } = el.dataset, day = until && until !== from ? `${dayWords(from)} – ${dayWords(until)}` : dayWords(from);
  return { date: from, until: until || from, day, what: `documents near ${day}`, one: `document near ${day}` };
}
// queued: started while every agent was busy (workers.rs: MAX at once); it starts when one finishes
const working = (w) => w.state === "starting" || w.state === "queued" || w.state === "running";

// -- a name looked up for its card (#135): an agent (worker.py: lookup) finds who or what it is --------
// Started from the card, one name at a time. Looking a name up adds it to the entity list (a name the
// user asked about is worth noticing again); the agent writes its summary and evidence there. While it
// works, the name is marked busy wherever it is in an open document; when it's done, the marks flash.
const LOOKUP = new Map();        // entity -> {key, pane, name, state, text}
const JUST_LOOKED = new Set();   // entities whose marks flash, a moment after their lookup ends
const lookupKey = (id) => `@entity/${id}/lookup`;
const lookingUp = (id) => { const l = LOOKUP.get(id); return !!l && working(l); };
function redrawMarks() {
  for (const p of adhoc.panes) if (p.kind === "document" && p.info) p.drawBoxes?.();
  entityCard.refresh();
}
async function lookUp(pane, x) {
  let id = x.known ? x.entities[0] : null;
  if (!id) {
    // a suggestion: added to the entity list first, as the user's, named as `e` would name it
    const name = x.kind === "person" ? x.form.replace(/^(?:Mr|Mrs|Ms|Dr|Judge|Justice)\.?\s+/, "") : x.form;
    const kind = ENTITY_KIND[x.kind] ? x.kind : "other";
    const same = (adhoc.annotations.entities || []).find((e) => e.name.toLowerCase() === name.toLowerCase() && e.kind === kind);
    if (same) id = same.entity;
    else {
      const r = await annotate({ op: "define-entity", name, kind, aliases: x.form !== name ? [x.form] : [] });
      id = r.events?.find((e) => e.op === "define-entity")?.entity;
      if (!id) return;
    }
  }
  if (lookingUp(id)) return;
  const e = entityById(id);
  LOOKUP.set(id, { key: lookupKey(id), pane: pane.id, name: e?.name || x.form, form: x.form, state: "starting", text: "starting" });
  post({ type: "worker-start", pane: pane.id, task: "lookup", entity: id, doc: pane.info?.doc });
  redrawMarks();
}
function lookupEvent(key, ev) {
  const id = key.split("/")[1], l = LOOKUP.get(id) || LOOKUP.set(id, { key, name: id, state: "running" }).get(id);
  if (ev.type === "start") Object.assign(l, { state: "running", name: ev.title || l.name, text: "starting" });
  else if (ev.type === "progress")
    l.text = ev.step === "search" ? `searching ${ev.query}` : ev.step === "read" ? `reading “${ev.title}”` : `found “${ev.title}”`;
  else if (ev.type === "done") Object.assign(l, { state: ev.state === "done" ? "done" : "failed", error: ev.summary });
  else if (ev.type === "error") Object.assign(l, { state: "failed", error: ev.error });
  else if (ev.type === "exit") {
    if (ev.dropped) LOOKUP.delete(id);
    else if (working(l)) Object.assign(l, ev.code === 0 ? { state: "done" } : { state: "failed", error: l.error || ev.stderr || "it stopped" });
  }
  if (ev.type === "done" || ev.type === "error") {
    if (l.state === "failed") toast(`The agent couldn't look up ${l.name}: ${l.error || "it stopped"}`);
    JUST_LOOKED.add(id);
    setTimeout(() => { JUST_LOOKED.delete(id); redrawMarks(); }, 1600);
    refreshAnnotations().then(redrawMarks);
  }
  redrawMarks();
}
// -- a passage checked (worker.py: Otherwise): does anything say otherwise? ------------------------
// Started from the status line while a passage is selected. Claude Sonnet searches the matter for what
// contradicts it, confirms it, or adds to it; the answer is kept (workspace/checks) and shown beside the
// document, under "Does anything say otherwise?".
const CHECKING = new Map();      // "@check/DOC/A-B" -> {key, pane, doc, layer, chars, passage, state, text, error}
const CHECKED = new Map();       // doc -> the checks finished in this session (kept ones come with the document)
// `deeper`: a check to look further for (its card's "Dig deeper"); else the passage selected
function startCheck(p, text, deeper = null) {
  const sel = deeper ? deeper.select?.char : p?.selection?.select?.char;
  if (p?.kind !== "document" || !sel || !p.info) return;
  const [a, b] = sel;
  if (b - a > 4000) return toast("Select at most about a page to check");
  const key = `@check/${p.info.doc}/${a}-${b}`;
  if (CHECKING.get(key) && working(CHECKING.get(key))) return toast("An agent is checking that passage already");
  const layer = deeper ? deeper.layer || p.layer : p.selection.layer || p.layer;
  CHECKING.set(key, { key, pane: p.id, doc: p.info.doc, layer, chars: [a, b], passage: text || "", state: "starting", text: "starting",
                      ...(deeper ? { deeper: deeper.check } : {}) });
  post({ type: "worker-start", pane: p.id, task: "otherwise", doc: p.info.doc, layer, start: a, end: b, user: adhoc.user,
         ...(deeper ? { deeper: deeper.check } : {}) });
  p.renderAnnotations();
}
// how far a check looked: a meter, and its searches and reads (the searches themselves on hover)
function lookedHowFar(c) {
  const n = (c.searched || []).length, r = c.read;
  const score = n + (r ?? n);             // the first checks didn't count their reads: take them as many as the searches
  const level = score < 10 ? 1 : score < 18 ? 2 : 3;
  const word = ["", "A quick look", "A fair look", "A thorough look"][level];
  const facts = [plural(n, "search", "searches"), ...(r != null ? [plural(r, "document") + " read"] : []),
                 ...((c.rounds || 1) > 1 ? [plural(c.rounds, "round")] : [])].join(" · ");
  return el("div", { class: "check-far", title: n ? "It searched for:\n" + c.searched.join("\n") : "" },
    el("span", { class: "meter l" + level, "aria-label": word }, el("i"), el("i"), el("i")),
    el("span", {}, el("b", {}, word), ": " + facts));
}
function checkEvent(key, ev) {
  const c = CHECKING.get(key);
  if (!c) return;
  if (ev.type === "start") Object.assign(c, { state: "running", text: "starting" });
  else if (ev.type === "progress")
    c.text = ev.step === "search" ? `searching ${ev.query}` : ev.step === "read" ? `reading “${ev.title}”` : ev.step === "found" ? `found “${ev.title}”` : c.text;
  else if (ev.type === "check") {
    const list = CHECKED.get(c.doc) || CHECKED.set(c.doc, []).get(c.doc);
    const i = list.findIndex((x) => x.check === ev.check);
    if (i >= 0) list.splice(i, 1);
    list.push({ ...ev, read: Array.isArray(ev.read) ? ev.read.length : ev.read });
    c.state = "done";
  } else if (ev.type === "error") Object.assign(c, { state: "failed", error: ev.error });
  else if (ev.type === "exit") {
    if (ev.dropped) c.state = "stopped";
    else if (working(c)) Object.assign(c, ev.code === 0 ? { state: "done" } : { state: "failed", error: c.error || ev.stderr || "it stopped" });
  }
  if (c.state === "failed" && !c.told) { c.told = true; toast(`The agent couldn't check the passage: ${c.error || "it stopped"}`); }
  if (c.state === "done" || c.state === "stopped") CHECKING.delete(key);      // its record is in CHECKED
  for (const q of adhoc.panes) if (q.kind === "document" && q.info?.doc === c.doc) q.renderAnnotations();
}

// -- a document read by an agent (docread.py): its outline, or a question's answers ---------------
const READING = new Map();       // "@doc/DOC/outline", "@doc/DOC/find:N" -> {key, pane, task, layer, state, …}
const OUTLINES = new Map();      // layer -> the outline an agent just made (a kept one comes with the document)
adhoc.askCount = 0;
const readKey = (doc, task, n) => `@doc/${doc}/${task}${task === "find" ? ":" + n : ""}`;
function readingEvent(key, ev) {
  const r = READING.get(key);
  if (!r) return;
  if (ev.type === "start") r.state = "running";
  else if (ev.type === "done") Object.assign(r, { state: ev.state === "done" ? "done" : ev.state, error: ev.summary || r.error });
  else if (ev.type === "error") Object.assign(r, { state: "failed", error: ev.error });
  else if (ev.type === "exit") {
    if (ev.dropped) r.state = "stopped";
    else if (working(r)) Object.assign(r, ev.code === 0 ? { state: "done" } : { state: "failed", error: r.error || ev.stderr || "it stopped" });
  }
  const p = pane(r.pane);
  if (ev.type === "done" && ev.state === "done") {
    if (r.task === "outline") {
      OUTLINES.set(ev.layer, { entries: ev.entries || [], model: ev.model, at: ev.at });
      if (!ev.kept && !(ev.entries || []).length) toast("The agent found no parts to outline");
    } else if (p?.asked === r) { r.note = ev.note; p.answered(ev); }
  }
  if (r.state === "failed" && (r.task === "outline" || p?.asked === r)) toast(`The agent couldn't read the document: ${r.error || "it stopped"}`);
  if (!working(r) && r.task === "find" && p?.asked !== r) READING.delete(key);
  for (const q of adhoc.panes) if (q.kind === "document" && q.info?.doc === key.split("/")[1]) q.renderAnnotations();
}
function redrawWork() {
  for (const p of adhoc.panes) if (p.rooms && p.room) p.drawRoomChrome(p.roomSection(p.room));
}
adhoc.workerStarted = (paneId, r) => {
  const lk = String(r.queued || r.started || r.running || "");
  const sp = pane(paneId);
  if (sp?.kind === "suggest" && (lk.startsWith("@issue/") || r.error)) return sp.started(r);
  if (lk.startsWith("@check/")) {
    const c = CHECKING.get(lk);
    if (c && r.queued && c.state === "starting") c.state = "queued";
    if (c) for (const q of adhoc.panes) if (q.kind === "document" && q.info?.doc === c.doc) q.renderAnnotations();
    return;
  }
  if (r.error && [...CHECKING.values()].some((c) => c.state === "starting" && c.pane === paneId)) {
    for (const [k, c] of CHECKING) if (c.state === "starting" && c.pane === paneId) { Object.assign(c, { state: "failed", error: r.error }); checkEvent(k, { type: "noop" }); }
    return;
  }
  if (lk.startsWith("@doc/")) {
    const j = READING.get(lk);
    if (j && r.queued && j.state === "starting") j.state = "queued";
    if (j) for (const q of adhoc.panes) if (q.kind === "document" && q.info?.doc === lk.split("/")[1]) q.renderAnnotations();
    return;
  }
  if (r.error && [...READING.values()].some((j) => j.state === "starting" && j.pane === paneId)) {
    for (const [k, j] of READING) if (j.state === "starting" && j.pane === paneId) { Object.assign(j, { state: "failed", error: r.error }); readingEvent(k, { type: "noop" }); }
    return;
  }
  if (lk.startsWith("@entity/")) {
    const l = LOOKUP.get(lk.split("/")[1]);
    if (l && r.queued && l.state === "starting") Object.assign(l, { state: "queued", text: "waiting for a free agent" });
    return redrawMarks();
  }
  if (r.error && [...LOOKUP.values()].some((l) => l.state === "starting" && l.pane === paneId)) {
    for (const [id, l] of LOOKUP) if (l.state === "starting" && l.pane === paneId) LOOKUP.delete(id);
    toast(r.error);
    return redrawMarks();
  }
  const q = r.queued && WORK.get(r.queued);
  if (q && q.state === "starting") Object.assign(q, { state: "queued", text: "waiting for a free agent" });
  if (r.error) {
    toast(r.error);
    for (const w of WORK.values()) if (w.state === "starting" && w.pane === paneId) Object.assign(w, { state: "failed", error: r.error });
  }
  redrawWork();
};
adhoc.workerEvent = (paneId, key, ev) => {
  if (key.startsWith("@entity/")) return lookupEvent(key, ev);
  if (key.startsWith("@doc/")) return readingEvent(key, ev);
  if (key.startsWith("@check/")) return checkEvent(key, ev);
  if (key.startsWith("@issue/")) return adhoc.panes.find((p) => p.kind === "suggest" && p.key === key)?.event(ev);
  if (ev.type === "exit" && ev.dropped) { WORK.delete(key); redrawWork(); return; }     // stopped while waiting
  const [map, room, tk] = key.split("/"), [task, date] = tk.split(":");
  const w = WORK.get(key) || WORK.set(key, { key, map, room, task, ...(date ? nearWork({ dataset: { from: date } }) : {}),
                                             pane: paneId, title: room, state: "running", found: 0 }).get(key);
  if (ev.type === "start") Object.assign(w, { state: "running", title: ev.title || w.title, text: "starting" });
  else if (ev.type === "progress") {
    if (ev.step === "search") w.text = `searching ${ev.query}`;
    else if (ev.step === "read") w.text = `reading “${ev.title}”`;
    else if (ev.step === "found") Object.assign(w, { found: ev.found, text: `found “${ev.title}”` });
  } else if (ev.type === "done")
    Object.assign(w, { state: ev.state, found: ev.found, before: ev.before || 0, searches: ev.searches, summary: ev.summary });
  else if (ev.type === "error") Object.assign(w, { state: "failed", error: ev.error });
  else if (ev.type === "exit" && working(w))
    Object.assign(w, ev.code === 0 ? { state: "done" } : { state: "failed", error: w.error || ev.stderr || "it stopped" });
  // started for a room the user isn't in (a neighbour's right-click menu, #110): say how it ended,
  // since that room's status line isn't on screen
  const p = pane(w.pane);
  if ((ev.type === "done" || ev.type === "error") && !(p?.rooms && (p.room === w.room || p.roomSection(p.room)?.dataset.of === w.room))) {
    if (w.state === "failed") toast(`The agent couldn't look for ${w.title}: ${w.error || "it stopped"}`);
    else if (w.state === "done") toast(w.before && !w.found ? `The agent found no new ${workWhat(w)}`
      : `The agent found ${w.found}${w.before ? " more" : ""} ${workWhat(w, w.found)}`);
  }
  redrawWork();
};

// -- services: a pane's form, answered by code Claude runs in the container ------------------

const serving = new Map();
let serveSeq = 0;
function serve(p, name, values) {
  const id = ++serveSeq;
  serving.set(id, p);
  $(".status", p.head).textContent = "asking " + name + "…";
  post({ type: "svc", id, name, values });
}
adhoc.served = (id, result) => {
  const p = serving.get(id);
  serving.delete(id);
  if (!p) return;
  $(".status", p.head).textContent = "";
  if (result.error) return toast(result.error);
  p.sequence = null;
  p.load(result.content);
  changed();
};

// -- annotations ----------------------------------------------------------------------------

async function refreshAnnotations() {
  try {
    const before = JSON.stringify(adhoc.annotations.entities || []);
    const graph = (a) => JSON.stringify([a.links || [], a.facets || [], a.filed || []]);
    const graphBefore = graph(adhoc.annotations);
    adhoc.annotations = await getJSON("/api/annotations");
    adhoc.annotations.entities ||= [];
    for (const k of ["links", "facets", "filed", "bundles"]) adhoc.annotations[k] ||= [];
    const entitiesChanged = JSON.stringify(adhoc.annotations.entities) !== before;
    const graphChanged = graph(adhoc.annotations) !== graphBefore;
    for (const p of adhoc.panes) {
      p.renderAnnotations?.();
      if (entitiesChanged) p.loadEntities?.();
    }
    facetButton();
    if (graphChanged) facetRefresh();
    else if (entitiesChanged) entityCard.refresh();
  } catch {}
}
// What an overview row names (#111), drawn by the host tool (adhoc open-pane): a page, a list, the
// documents with a tag… opened as Claude's `view` commands would, without asking Claude.
const openWaiting = new Map();
let openSeq = 0;
function openPane(what, ref, from, args = []) {
  // a map already open somewhere is brought forward, not drawn twice
  const open = what === "map" && adhoc.panes.find((p) => p.rooms?.dataset.map === ref);
  if (open) { reveal(open.id); focus(open.id); return; }
  const id = ++openSeq;
  openWaiting.set(id, from?.id);
  toast("Opening…");
  post({ type: "open-pane", id, args: [what, ref, ...args] });
}
adhoc.openPaneReady = (id, r) => {
  const from = openWaiting.get(id);
  openWaiting.delete(id);
  if (r.error || r.refused) { toast(r.error || r.refused); return; }
  $("#toast").hidden = true;
  // an entity's room in a map already open: taken there, the room left behind one step back
  const open = r.map && adhoc.panes.find((p) => p.rooms?.dataset.map === r.map);
  if (open) {
    reveal(open.id); focus(open.id);
    // a room the pane's drawing doesn't have yet (the map was added to since): drawn again, then shown
    if (r.room && open.roomSection(r.room)) open.showRoom(r.room); else if (r.room) { open.roomGoal = r.room; open.load(r.content); }
    return;
  }
  // a list (its rows open in a document pane beside it) in a tab of its own, as `view list` puts it;
  // anything else beside the overview
  const p = addPane(new WebPane(newPaneId(), r.kind || "custom", r.content, r.title), true, from && !r.preview ? { beside: from } : {});
  p.sequence = r.sequence || null;
  if (r.room) p.roomGoal = r.room;           // shown once the map is drawn, with its lobby a step back
  if (r.preview) p.link = addPane(new DocumentPane(newPaneId()), false, { beside: p.id }).id;
  renderTabs();
};
// "list parts": the host tool (adhoc meta-pane, as `view meta`) lists a
// metadocument's parts; the pane opens beside the one asked from, with a preview
const metaWaiting = new Map();
let metaSeq = 0;
function metaPane(args, from) {
  const id = ++metaSeq;
  metaWaiting.set(id, from?.id);
  toast("Listing…");
  post({ type: "meta-pane", id, args });
}
adhoc.metaPaneReady = async (id, r) => {
  const from = metaWaiting.get(id);
  metaWaiting.delete(id);
  if (r.error || r.refused) { toast(r.error || r.refused); return; }
  const p = addPane(new WebPane(newPaneId(), "list", r.content, r.title), true, from ? { beside: from } : {});
  p.sequence = r.sequence || null;
  // the document pane it was asked from is its preview: a row opens where the user was reading
  p.link = from && paneKind(from) === "document" ? from : addPane(new DocumentPane(newPaneId()), false, { beside: p.id }).id;
  renderTabs();
};
// The ☰ menu's Usage: what this matter has used of the API key (usage.py), from the host tool
function usagePane() {
  const id = ++metaSeq;
  post({ type: "usage-pane", id });
}
adhoc.usagePaneReady = (id, r) => {
  if (r.error || r.refused) { toast(r.error || r.refused); return; }
  const open = adhoc.panes.find((p) => p.kind === "usage");
  if (open) { open.load(r.content); reveal(open.id); return; }
  addPane(new WebPane(newPaneId(), "usage", r.content, r.title), true);
  renderTabs();
};
const annotateWaiting = new Map();
let annotateSeq = 0;
function annotate(request) {
  const id = ++annotateSeq;
  return new Promise((res) => { annotateWaiting.set(id, res); post({ type: "annotate", id, request }); });
}
adhoc.annotated = (id, result) => {
  const res = annotateWaiting.get(id);
  annotateWaiting.delete(id);
  if (result.error || result.refused) toast(result.error || result.refused);
  refreshAnnotations();
  res?.(result);
};
async function familyOf(doc) {
  let top = await docInfo(doc);
  while (top.parent) top = await docInfo(top.parent.doc);
  const out = [], todo = [top];
  while (todo.length) {
    const d = todo.shift();
    out.push({ doc: d.doc });
    for (const c of d.children) todo.push(await docInfo(c.doc));
  }
  return out;
}
async function applyTag(tag, scope = "selection") {
  const p = focusedPane();
  if (!p) return;
  let targets = p.targets();
  if (scope !== "selection") {
    const docs = [...new Set(targets.map((t) => t.doc))];
    targets = [];
    for (const d of docs) {
      if (scope === "family") targets.push(...await familyOf(d));
      else targets.push({ doc: d }, ...(await docInfo(d)).duplicates.map((x) => ({ doc: x })));
    }
  }
  if (!targets.length) return toast("Nothing selected to tag");
  const has = (t) => adhoc.annotations.tags.some((x) => x.tag === tag && JSON.stringify([x.target.doc, x.target.layer || null, x.target.select || null]) ===
    JSON.stringify([t.doc, t.layer || null, t.select || null]));
  const op = targets.every(has) ? "untag" : "tag";
  for (const t of targets) await annotate({ op, tag, target: t });
  toast(`${op === "tag" ? "Tagged" : "Untagged"} ${tag} on ${targets.length} item${targets.length > 1 ? "s" : ""}`);
}

function openPalette() {
  const box = $("#palette"), input = $("#palette-input"), list = $("#palette-list");
  let on = 0;
  const defs = () => adhoc.annotations.definitions;
  const matches = () => defs().filter((d) => d.tag.toLowerCase().includes(input.value.toLowerCase()));
  const draw = () => {
    const ms = matches();
    on = Math.min(on, Math.max(0, ms.length - 1));
    list.replaceChildren(...ms.map((d, i) => el("li", { class: i === on ? "on" : "" },
      el("span", { style: `color:${d.color || "inherit"}` }, d.tag), el("span", { class: "k" }, (d.group ? d.group + " · " : "") + (d.hotkey || "")))));
    if (!ms.length && input.value.trim()) list.replaceChildren(el("li", { class: "on" }, `Define new tag “${input.value.trim()}”`));
  };
  box.hidden = false; input.value = ""; draw(); input.focus();
  input.oninput = draw;
  input.onkeydown = async (ev) => {
    ev.stopPropagation();
    const ms = matches();
    if (ev.key === "Escape") { box.hidden = true; }
    else if (ev.key === "ArrowDown") { on = Math.min(on + 1, ms.length - 1); draw(); }
    else if (ev.key === "ArrowUp") { on = Math.max(on - 1, 0); draw(); }
    else if (ev.key === "Enter") {
      // Enter: the selection (or document); Shift+Enter: its whole family; Ctrl+Enter: it and its exact duplicates
      box.hidden = true;
      let tag = ms[on]?.tag;
      if (!tag && input.value.trim()) {
        tag = input.value.trim();
        const r = await annotate({ op: "define-tag", tag });
        if (r.error || r.refused) return;
      }
      if (tag) applyTag(tag, ev.shiftKey ? "family" : ev.ctrlKey ? "dupes" : "selection");
    }
  };
}
function noteEditor(request, title, body = "") {
  const box = $("#note-editor"), ta = $("#note-text");
  $("#note-title").textContent = title;
  box.hidden = false; ta.value = body; ta.focus();
  ta.onkeydown = (ev) => {
    ev.stopPropagation();
    if (ev.key === "Escape") box.hidden = true;
    else if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
      box.hidden = true;
      if (ta.value.trim()) annotate({ ...request, body: ta.value });
    }
  };
}
function newNote() {
  const p = focusedPane();
  if (!p || p.kind !== "document" || !p.info) return toast("Notes attach to a document or a selection in one");
  const t = p.target();
  noteEditor({ op: "note", target: t }, t.select ? "Note on the selection" : "Note on the document");
}

// -- the entity layer ---------------------------------------------------------------------------
// Known entities come from the annotation log; suggestions from the entities
// index (detected when documents are indexed, so nothing waits on them).
// Hovering a mention shows a card; clicking selects it, so "who's this?"
// reaches Claude through `view selection`.

const ENTITY_KIND = { person: "person", organization: "organization", term: "defined term", identifier: "number",
                      contract: "contract", event: "event", place: "place", thing: "thing", other: "entity" };
function entityById(id) { return (adhoc.annotations.entities || []).find((e) => e.entity === id); }
async function refreshCandidates(force = false) {
  if (!force && Date.now() - adhoc.candidatesAt < 60000) return;
  adhoc.candidatesAt = Date.now();
  try { adhoc.candidates = await getJSON("/api/entity-candidates"); } catch {}
}
function cycleEntityMode() {
  const order = ["all", "known", "off"];
  adhoc.entityMode = order[(order.indexOf(adhoc.entityMode) + 1) % order.length];
  try { localStorage.setItem("adhoc.entityMode", adhoc.entityMode); } catch {}
  for (const p of adhoc.panes) if (p.kind === "document") { p.updateEntityStat(); p.drawBoxes(); }
  entityCard.hide();
  toast({ all: "Entities: known and suggested", known: "Entities: known only", off: "Entities hidden" }[adhoc.entityMode] + " (E)");
  changed();
}
const shortDate = (at) => { try { return new Date(at).toLocaleDateString(undefined, { month: "short", day: "numeric" }); } catch { return ""; } };
const who = (by) => by === "claude" ? "your agent" : by === adhoc.user ? "you" : (by || "").replace("user:", "");

// -- links and facets --------------------------------------------------------------------------
// Links join two entities (a relation, its evidence); facets are issues that
// entities, links, notes and tags are filed under (annotations.py). With a
// facet chosen (F, or the ◇ button), what isn't filed under it is dimmed.

function linkById(id) { return (adhoc.annotations.links || []).find((l) => l.link === id); }
// the bundles that hold a document, or part of it (annotations.py: bundles_of)
function bundlesOf(doc) { return (adhoc.annotations.bundles || []).filter((b) => (b.parts || []).some((p) => p.doc === doc)); }
function linkSentence(l) { return `${entityById(l.from)?.name || "?"} ${l.rel} ${entityById(l.to)?.name || "?"}`; }
function itemKey(i) { const [k, v] = Object.entries(i || {})[0] || []; return k ? `${k}:${v}` : "?"; }
function facetsOf(kind, id) {
  const A = adhoc.annotations;
  const keys = [`${kind}:${id}`];
  if (kind === "note") {          // a reply is filed where its thread is
    let n = A.notes.find((x) => x.note === id); const seen = new Set();
    while (n?.parent && !seen.has(n.note)) { seen.add(n.note); n = A.notes.find((x) => x.note === n.parent) || null; if (n) keys.push(`note:${n.note}`); }
  }
  return [...new Set((A.filed || []).filter((f) => keys.includes(itemKey(f.item))).map((f) => f.facet))];
}
function inFacet(kind, id) { return !adhoc.facet || facetsOf(kind, id).includes(adhoc.facet); }
function setFacet(f, quiet = false) {
  adhoc.facet = f || null;
  try { f ? localStorage.setItem("adhoc.facet", f) : localStorage.removeItem("adhoc.facet"); } catch {}
  facetRefresh();
  if (!quiet) toast(f ? `Showing the issue “${f}”: the rest is dimmed (F to change)` : "Showing all issues");
  changed();
}
function facetButton() {
  const b = $("#facet-btn");
  if (!b) return;
  b.hidden = !(adhoc.annotations.facets || []).length && !adhoc.facet;
  b.textContent = adhoc.facet ? "◆ " + adhoc.facet : "◇";
  b.classList.toggle("on", !!adhoc.facet);
}
function facetRefresh() {
  facetButton();
  for (const p of adhoc.panes) if (p.kind === "document") { p.drawBoxes?.(); p.renderAnnotations?.(); } else if (p.kind === "suggest") p.render();
  entityCard.refresh();
}
function facetMenu(anchor) {
  if (!anchor) return;
  const A = adhoc.annotations, fs = A.facets || [];
  const count = (f) => (A.filed || []).filter((x) => x.facet === f).length;
  showMenu(anchor, [{ heading: "Issue: show what is filed under it (F)" },
    { label: "All issues", checked: !adhoc.facet, onclick: () => setFacet(null) },
    ...fs.map((f) => ({ label: f.facet, hint: String(count(f.facet)), title: f.description || "", checked: adhoc.facet === f.facet,
                        onclick: () => setFacet(f.facet) })),
    ...(fs.length ? [] : [{ label: "No issues yet: ask your agent to define some", disabled: true }]),
    ...(adhoc.facet ? ["-", { label: `Suggest what to file under “${adhoc.facet}”…`, title: "An agent suggests; you take or leave each", onclick: () => openSuggest(adhoc.facet) }] : []),
    "-", { label: "Ask your agent to file things under an issue…", onclick: () => suggest(adhoc.facet
      ? `File the entities, links and notes that bear on “${adhoc.facet}” under that facet.`
      : "Define facets for the main issues in this matter, and file the key entities, links and notes under them.") }]);
}
window.addEventListener("storage", (ev) => { if (ev.key === "adhoc.facet") { adhoc.facet = ev.newValue || null; facetRefresh(); changed(); } });
(() => {
  const b = el("button", { id: "facet-btn", class: "icon-btn", "aria-label": "Issue: show what is filed under one (F)", "aria-haspopup": "menu",
    title: "Issue (facet): show what is filed under one, dim the rest (F)", onclick: (ev) => facetMenu(ev.currentTarget) }, "◇");
  $("#top-tools")?.prepend(b);
  facetButton();
})();

const entityCard = {
  el: null, pane: null, mention: null, showTimer: null, hideTimer: null, stack: [],
  pinned: false,          // shown by Claude (view card): stays until the user moves on
  init() {
    this.el = $("#entity-card");
    this.el.addEventListener("mouseenter", () => clearTimeout(this.hideTimer));
    this.el.addEventListener("mouseleave", () => this.hoverOff());
    document.addEventListener("mousedown", (ev) => { if (this.pinned && !this.el.contains(ev.target)) this.hide(); }, true);
  },
  hoverOn(pane, x, ev, frame) {
    clearTimeout(this.hideTimer);
    if (this.mention === x && !this.el.hidden) return;
    if (this.pinned && this.pane === pane && this.mention?.start === x.start && this.mention?.end === x.end) return;
    clearTimeout(this.showTimer);
    const off = frame ? frame.getBoundingClientRect() : { left: 0, top: 0 };
    const at = [ev.clientX + off.left, ev.clientY + off.top];
    // a card Claude showed gives way only to a name the pointer stays on, not one it passes over
    this.showTimer = setTimeout(() => this.show(pane, x, at), this.pinned ? 600 : this.el.hidden ? 280 : 60);
  },
  hoverOff() {
    if (this.pinned) return;
    clearTimeout(this.showTimer);
    clearTimeout(this.hideTimer);
    this.hideTimer = setTimeout(() => this.hide(), 250);
  },
  hide() { clearTimeout(this.showTimer); this.el.hidden = true; this.mention = null; this.stack = []; this.pinned = false; },
  // Claude showing the user a card (view card): where the mention is, until they move on
  pin(pane, x, at) {
    clearTimeout(this.showTimer); clearTimeout(this.hideTimer);
    this.show(pane, x, at);
    this.pinned = true;           // after show, which unpins another mention's
    this.el.classList.add("pinned");
  },
  refresh() { if (!this.el.hidden && this.pane && this.mention) this.show(this.pane, this.mention, this.at); },
  show(pane, x, at) {
    if (this.mention !== x) { this.stack = []; this.pinned = false; this.el.classList.remove("pinned"); }
    this.pane = pane; this.mention = x; this.at = at;
    if (this.stack.length) return this.showEntity(this.stack[this.stack.length - 1], false);
    if (x.isDate) return dateCard.show(this, pane, x, at);
    const body = x.known ? x.entities.map((id) => this.knownBlock(pane, entityById(id))).filter(Boolean) : [this.suggestedBlock(pane, x)];
    this.el.replaceChildren(...body, el("div", { class: "ec-foot" }, x.claude ? "Your agent showed you this · Esc closes"
      : x.known ? "Click to select, then ask your agent · e edits"
      : "Not in the entity list · click to select and ask your agent · e adds it"));
    this.place(at);
  },
  place(at) {
    this.el.hidden = false;
    const w = this.el.offsetWidth, h = this.el.offsetHeight;
    let left = Math.min(at[0] + 12, innerWidth - w - 8), top = at[1] + 18;
    if (top + h > innerHeight - 8) top = Math.max(8, at[1] - h - 12);
    Object.assign(this.el.style, { left: Math.max(8, left) + "px", top: top + "px" });
  },
  // from one entity to another, inside the card: the names in a summary, and
  // the entities a link joins, are links themselves; ← goes back
  showEntity(id, push = true) {
    if (push) this.stack.push(id);
    const e = entityById(id);
    if (!e) { this.stack.pop(); return; }
    const back = el("a", { class: "ec-back", onclick: (ev) => { ev.stopPropagation(); this.stack.pop(); this.show(this.pane, this.mention, this.at); } },
      "← " + (this.stack.length > 1 ? entityById(this.stack[this.stack.length - 2])?.name || "back" : "back"));
    this.el.replaceChildren(el("div", { class: "ec-nav" }, back), this.knownBlock(this.pane, e),
      el("div", { class: "ec-foot" }, "Not selected: hover a name in the document to select it"));
    this.place(this.at);
  },
  // text with the known entities it names made into links to their cards
  linkify(text, self) {
    const cps = Array.from(text);
    const ents = (adhoc.annotations.entities || []).filter((x) => x.entity !== self);
    const found = findEntityMentions(cps, ents);
    if (!found.length) return [text];
    const out = [];
    let at = 0;
    for (const m of found) {
      if (m.start > at) out.push(cps.slice(at, m.start).join(""));
      const id = m.entities[0];
      out.push(el("a", { class: "ec-ent", title: entityById(id)?.summary || "", onclick: (ev) => { ev.stopPropagation(); this.showEntity(id); } },
        cps.slice(m.start, m.end).join("")));
      at = m.end;
    }
    if (at < cps.length) out.push(cps.slice(at).join(""));
    return out;
  },
  connections(pane, e) {
    const links = (adhoc.annotations.links || []).filter((l) => l.from === e.entity || l.to === e.entity);
    if (!links.length) return [];
    links.sort((a, b) => (inFacet("link", b.link) - inFacet("link", a.link)) || String(a.date || "").localeCompare(String(b.date || "")));
    const shown = links.slice(0, 8);
    const rows = shown.map((l) => {
      const out = l.from === e.entity, other = entityById(out ? l.to : l.from);
      const ev = (l.see || [])[0];
      const name = other ? el("a", { class: "ec-ent", onclick: (x) => { x.stopPropagation(); this.showEntity(other.entity); } }, other.name) : "?";
      // read from this entity: "signed for Dock 4 delivery", or "Tri-County Freight Lines carried" (it)
      return el("div", { class: "ec-link" + (inFacet("link", l.link) ? "" : " muted") + (ev ? "" : " bare"), title: linkSentence(l) + (l.summary ? "\n" + l.summary : "") },
        ...(out ? [el("span", { class: "ec-rel" }, l.rel), " ", name] : [name, " ", el("span", { class: "ec-rel" }, l.rel)]),
        l.date ? el("span", { class: "ec-date" }, " " + l.date) : "",
        ev ? el("a", { class: "ec-ev", title: "Open the evidence", onclick: (x) => { x.stopPropagation(); this.hide(); pane?.highlight(ev, linkSentence(l)); } }, " evidence")
           : el("span", { class: "ec-ev none", title: "No document recorded for this link" }, " no evidence"));
    });
    const more = links.length - shown.length;
    return [el("div", { class: "ec-links" }, el("div", { class: "ec-label" }, "Connections"), ...rows,
      ...(more ? [el("div", { class: "ec-why" }, `${more} more: ask your agent to draw them (view graph)`)] : []))];
  },
  knownBlock(pane, e) {
    if (!e) return null;
    const see = (e.see || []).slice(0, 3).map((t) => el("a", { class: "ec-see", title: "open",
      onclick: () => { this.hide(); pane.highlight(t, e.name); } }, "“" + ((t.quote?.exact || "the document").replace(/\s+/g, " ").slice(0, 60)) + "”"));
    const facets = facetsOf("entity", e.entity);
    return el("div", { class: "ec-entity" },
      el("div", { class: "ec-head" }, el("span", { class: "ec-name" }, e.name), el("span", { class: "ec-kind" }, (ENTITY_KIND[e.kind] || e.kind) + (e.date ? " · " + e.date : ""))),
      e.summary ? el("div", { class: "ec-summary" }, ...this.linkify(e.summary, e.entity)) : el("div", { class: "ec-summary ec-empty" }, "Not described yet: select it and ask your agent."),
      ...(e.recap ? [el("div", { class: "ec-recap" }, el("span", { class: "ec-label" }, "Last time" + (e.recap_at ? ` (${shortDate(e.recap_at)})` : "") + ": "), ...this.linkify(e.recap, e.entity))] : []),
      ...this.connections(pane, e),
      ...(see.length ? [el("div", { class: "ec-sees" }, "See ", ...see.flatMap((a, i) => i ? [" · ", a] : [a]))] : []),
      ...(facets.length ? [el("div", { class: "ec-facets" }, ...facets.map((f) => el("span", { class: "ec-facet" + (f === adhoc.facet ? " on" : ""), title: "An issue it is filed under" }, f)))] : []),
      this.lookupLine(pane, e.entity, e),
      el("div", { class: "ec-by" }, `added by ${who(e.by)}` + (e.edited_by && e.edited_by !== e.by
        ? (e.looked_up?.at === e.edited_at ? ", described by an agent" : `, edited by ${who(e.edited_by)}`) : "")));
  },
  // an agent to look it up (#135): who or what it is, written to the entity list; or that one is at it
  lookupLine(pane, id, e) {
    if (!pane?.info) return "";
    // a suggestion just looked up is an entity now, though the card shown is still the suggestion's
    const l = id ? LOOKUP.get(id) : [...LOOKUP.values()].find((l) => working(l) && l.form && l.form === this.mention?.form);
    if (l && working(l))
      return el("div", { class: "ec-lookup busy" }, l.state === "queued" ? "An agent will look it up when one is free…" : `An agent is looking it up · ${l.text || "starting"}`);
    const again = !!e?.looked_up;
    return el("div", { class: "ec-lookup" },
      el("button", { title: "A quick agent searches the matter for who or what it is, and writes it here. "
                            + (id ? "" : "It is added to the entities. ") + "A few cents at most.",
                     onclick: (ev) => { ev.stopPropagation(); lookUp(pane, this.mention && (!id || this.mention.entities?.includes(id)) ? this.mention : { known: true, entities: [id] }); } },
         again ? "Look it up again" : "Look it up"),
      again ? el("span", { class: "ec-why" }, ` an agent looked it up ${shortDate(e.looked_up.at)}`) : "");
  },
  suggestedBlock(pane, x) {
    const c = adhoc.candidates[x.key] || {};
    const kind = { person: "possible person", organization: "organization", term: "defined term", identifier: "number" }[x.kind] || x.kind;
    const lines = [];
    if (x.kind === "term") {
      if (x.means) lines.push(el("div", { class: "ec-summary" }, el("span", { class: "ec-label" }, "Means: "), el("span", { class: "ec-literal" }, x.means)));
      else if (x.defined) {
        const t = pane.ents?.cps.slice(...x.defined).join("").replace(/\s+/g, " ") || "";
        lines.push(el("div", { class: "ec-summary" }, el("span", { class: "ec-label" }, "Defined: "), el("span", { class: "ec-literal" }, t.slice(0, 220))));
      }
      if (x.defined && !(x.basis || []).includes("definition"))
        lines.push(el("div", { class: "ec-sees" }, el("a", { onclick: () => { this.hide(); pane.highlight({ doc: pane.info.doc, layer: pane.layer, select: { char: x.defined } }, "definition"); } }, "Go to the definition")));
    }
    if (x.kind === "person") {
      const roles = c.roles || (x.role ? [x.role] : []);
      if (roles.length) lines.push(el("div", { class: "ec-summary" }, roles.join(", ")));
      const why = { title: "a title", initial: "an initial", address: "an email address", by: "a signature line", self: "\"I, …\"",
                    signature: "a sign-off", role: "a role beside it", esq: "Esq." };
      lines.push(el("div", { class: "ec-why" }, "Taken as a person for " + (x.basis || []).map((b) => why[b] || b).join(", ")));
    }
    if (x.kind === "identifier" && (c.labels || x.label)) lines.push(el("div", { class: "ec-summary" }, "Called " + (c.labels || [x.label]).join(", ")));
    if (x.kind !== "term" && c.docs) lines.push(el("div", { class: "ec-why" }, c.docs === 1 ? "Only in this document" : `In ${c.docs} documents`));
    return el("div", { class: "ec-entity suggested" },
      el("div", { class: "ec-head" }, el("span", { class: "ec-name" }, x.form), el("span", { class: "ec-kind" }, kind)), ...lines,
      this.lookupLine(pane, null, null));
  },
};

// -- date cards ----------------------------------------------------------------------------------
// Hovering a date (in the text, or the document's own in the date strip)
// shows where it sits in the matter's story: the document's place in its
// thread, how many documents are dated near it, the email a quoted header
// names, and the nearest events someone already marked as mattering
// (chronology entries, dated events in the entity list, key sets, pages'
// citations, documents tagged hot or key). docs/DATES.md has why.

const DATE_SOURCE = { sent: "Sent", attached: "Attached to an email sent", created: "Created", modified: "Last modified", metadata: "Dated" };
function markClass(x) {
  if (x.isDate) return "ent date";
  if (!x.known) return "ent sug";
  // an agent looking it up (#135): busy on the page; done, a moment's flash
  if (x.entities.some(lookingUp)) return "ent looking";
  if (x.entities.some((id) => JUST_LOOKED.has(id))) return "ent looked";
  return adhoc.facet && !x.entities.some((id) => inFacet("entity", id)) ? "ent muted" : "ent";
}
// "2026-03-09T10:14:00-05:00" -> "Mon, Mar 9, 2026, 10:14", in the time as written (no time-zone shift)
function fmtDay(s, weekday = true) {
  const m = /^(\d{4})-(\d{2})(?:-(\d{2}))?/.exec(s || "");
  if (!m) return s || "";
  const t = new Date(Date.UTC(+m[1], +m[2] - 1, +(m[3] || 1)));
  return t.toLocaleDateString(undefined, m[3] ? { timeZone: "UTC", year: "numeric", month: "short", day: "numeric", ...(weekday ? { weekday: "short" } : {}) }
                                                 : { timeZone: "UTC", year: "numeric", month: "long" });
}
function fmtDateTime(s, dayOnly) {
  const time = !dayOnly && /T(\d{2}:\d{2})/.exec(s || "");
  return fmtDay(s) + (time && time[1] !== "00:00" ? ", " + time[1] : "");
}
// "9 days before", "the same day", "3 months after"
function distance(from, to) {
  const a = dayNumber(from), b = dayNumber(to);
  if (a === null || b === null) return "";
  const n = b - a, abs = Math.abs(n), side = n < 0 ? "before" : "after";
  if (n === 0) return "same day";
  if (abs < 14) return `${abs} day${abs === 1 ? "" : "s"} ${side}`;
  if (abs < 60) return `${Math.round(abs / 7)} weeks ${side}`;
  if (abs < 730) return `${Math.round(abs / 30.44)} months ${side}`;
  return `${Math.round(abs / 365.25)} years ${side}`;
}

const dateCard = {
  seq: 0,
  async show(card, pane, x, at) {
    const seq = ++this.seq;
    const date = x.resolved, doc = pane.info?.doc;
    // a range or a week shows both ends; the card is about its first day
    const name = x.until ? (x.precision === "week" ? "Week of " : "") + `${fmtDay(date, false)} – ${fmtDay(x.until, false)}` : fmtDay(date);
    const head = el("div", { class: "ec-head" }, el("span", { class: "ec-name" }, name),
      el("span", { class: "ec-kind" }, x.strip ? (DATE_SOURCE[x.source] || "date").toLowerCase() : "date"));
    const lines = [];
    if (!x.strip) {
      const read = x.kind === "relative" || x.kind === "noyear";
      if (read) lines.push(el("div", { class: "ec-why" }, `“${x.form.replace(/\s+/g, " ")}”, counted from the document's date`));
      if (x.rel?.bare === "near") lines.push(el("div", { class: "ec-why" }, "Read as the nearer one; the text doesn't say whether it's before or after"));
      // an ambiguous numeric date: read day first or month first, why, and the other reading
      if (x.ambiguous) lines.push(el("div", { class: "ec-why" },
        `Read ${x.read || "month first"}${x.basis ? `: ${x.basis}` : ""}. Or ${fmtDay(x.alt, false)}, if the ${(x.read || "month first") === "day first" ? "month" : "day"} is written first`));
    }
    card.el.replaceChildren(el("div", { class: "ec-entity dc" }, head, ...lines, el("div", { class: "ec-empty" }, "…")));
    card.place(at);
    let r;
    try {
      const q = new URLSearchParams({ date, ...(doc ? { doc } : {}), ...(x.header?.who ? { who: x.header.who } : {}) });
      r = await getJSON("/api/around?" + q);
    } catch { r = null; }
    if (seq !== this.seq || card.mention !== x || card.el.hidden) return;
    const body = r ? this.body(pane, x, r) : [el("div", { class: "ec-empty" }, "The matter's dates couldn't be read.")];
    card.el.replaceChildren(el("div", { class: "ec-entity dc" }, head, ...lines, ...body),
      el("div", { class: "ec-foot" }, x.strip ? "Click an entry to open it" : "Click the date to select it, then ask your agent · click an entry to open it"));
    card.place(at);
  },
  open(pane, loc) { entityCard.hide(); openFromPane(pane, loc, true); },
  body(pane, x, r) {
    const out = [], date = r.date;
    // in-text: where this document stands relative to the date
    if (!x.strip && r.here?.date) {
      const d = distance(date, r.here.date.slice(0, 10));
      out.push(el("div", { class: "ec-summary" }, d === "same day" ? "This document is dated the same day."
        : `This document is dated ${fmtDay(r.here.date, false)}, ${d.replace("before", "earlier").replace("after", "later")}.`));
    }
    for (const q of r.quoted || [])
      out.push(el("div", { class: "ec-sees" }, "The email quoted here: ", el("a", { onclick: () => this.open(pane, "doc:" + q.doc) }, q.label)));
    if (r.quoted_missing)
      out.push(el("div", { class: "ec-why" }, `The email quoted here (${x.header.who}, ${fmtDay(date, false)}) isn't in the matter.`));
    // its thread
    // its thread, when the date is the document's own day (the thread places the document, not the date)
    const t = r.thread;
    if (t && t.size > 1 && (x.strip || r.here?.date?.slice(0, 10) === date)) {
      const nav = [];
      if (t.prev) nav.push(el("a", { title: t.prev.label, onclick: () => this.open(pane, "doc:" + t.prev.doc) }, `← ${fmtDay(t.prev.date, false)}`));
      if (t.next) nav.push(el("a", { title: t.next.label, onclick: () => this.open(pane, "doc:" + t.next.doc) }, `${fmtDay(t.next.date, false)} →`));
      out.push(el("div", { class: "ec-sees" }, `Message ${t.position} of ${t.size} in its thread`, ...(nav.length ? [": ", ...nav.flatMap((a, i) => i ? [" · ", a] : [a])] : [])));
    }
    // events: before, on, after
    const short = (d) => d.slice(0, 4) === date.slice(0, 4) && d.length >= 10
      ? new Date(Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10))).toLocaleDateString(undefined, { timeZone: "UTC", month: "short", day: "numeric" })
      : fmtDay(d, false);
    const row = (e, rel) => el("div", { class: "dc-row" + (e.here ? " here" : ""), title: (e.sources || []).join("; ") },
      el("span", { class: "dc-when" }, rel), el("span", { class: "dc-date" }, short(e.date)),
      e.doc || (e.loc && typeof e.loc === "object" && e.loc.doc)
        ? el("a", { class: "dc-label", onclick: () => this.open(pane, e.loc && (typeof e.loc === "string" || e.loc.doc) ? e.loc : "doc:" + e.doc) }, e.label)
        : el("span", { class: "dc-label" }, e.label),
      el("span", { class: "dc-src" }, (e.sources || [])[0] || ""));
    if (r.events) {
      const rows = [];
      if (r.more_before) rows.push(el("div", { class: "dc-more" }, `${r.more_before} earlier`));
      for (const e of r.before) rows.push(row(e, distance(date, e.date.slice(0, 10)).replace(" before", "")));
      rows.push(el("div", { class: "dc-row now" }, el("span", { class: "dc-when" }, "▸"), el("span", { class: "dc-date" }, short(date)),
        el("span", { class: "dc-label" }, r.on.length ? "" : x.strip ? "this document" : "this date")));
      for (const e of r.on) rows.push(row(e, ""));
      for (const e of r.after) rows.push(row(e, distance(date, e.date.slice(0, 10)).replace(" after", "")));
      if (r.more_after) rows.push(el("div", { class: "dc-more" }, `${r.more_after} later`));
      out.push(el("div", { class: "dc-line" }, ...rows));
    } else {
      out.push(el("div", { class: "ec-why" }, "No events marked yet. They come from chronologies, pages' citations, key sets, dated events in the entity list, and documents tagged hot or key. ",
        el("a", { onclick: () => suggest("Write a chronology of the key events, quoting the documents, and add the turning points to the entity list as dated events.") }, "Ask your agent for a chronology")));
    }
    // documents near it
    const n = r.near;
    if (n && n.count > (x.strip ? 1 : 0)) {
      const what = n.days ? `${plural(n.count, "document")} dated within ${n.days} days` : `${plural(n.count, "document")} dated in ${fmtDay(date)}`;
      out.push(el("div", { class: "ec-sees" }, el("a", { title: "Step through them in date order with ] and [", onclick: () => this.stepThrough(pane, n.docs, date) }, what),
        n.days && n.same_day > (x.strip ? 1 : 0) ? ` (${n.same_day} that day)` : ""));
    }
    return out;
  },
  // open the near documents beside the pane, as a sequence starting at the date
  stepThrough(pane, docs, date) {
    entityCard.hide();
    if (!docs.length) return;
    const items = docs.map((d) => "doc:" + d);
    const target = addPane(new DocumentPane(newPaneId()), true, { beside: pane.id });
    reveal(target.id);
    target.seqOpen({ items, position: 0, from: pane.id }, items[0]);
    toast(`${plural(items.length, "document")} near ${fmtDay(date, false)}: ] and [ step through them`);
  },
};

// e: add the selection (or the selected suggestion) to the entity list, or edit the entity it is
function entityEditor() {
  const p = focusedPane();
  if (!p || p.kind !== "document" || !p.info) return toast("Select a name in a document first");
  const x = p.selectionMention();
  const c = p.selection?.select?.char;
  const selected = c && p.ents && p.selection.layer === p.ents.layer ? p.ents.cps.slice(...c).join("").replace(/\s+/g, " ").trim() : "";
  const known = x?.known ? entityById(x.entities[0]) : null;
  if (!known && !selected) return toast("Select a name, or click one, then press e");
  const box = $("#entity-editor"), name = $("#ee-name"), kind = $("#ee-kind"), summary = $("#ee-summary");
  $("#ee-title").textContent = known ? `Edit ${known.name}` : "Add to the entities";
  name.value = known ? known.name : (x?.kind === "person" ? x.form.replace(/^(?:Mr|Mrs|Ms|Dr|Judge|Justice)\.?\s+/, "") : x?.form || selected);
  kind.value = known ? (ENTITY_KIND[known.kind] ? known.kind : "other") : (x?.kind || "other");
  summary.value = known ? known.summary || "" : (x?.kind === "term" && x.means ? x.means : "");
  summary.placeholder = known ? "What it is (shown when you hover over it)" : "What it is (optional: leave it for your agent)";
  box.hidden = false; name.focus(); name.select();
  const close = () => { box.hidden = true; p.body.focus(); };
  box.onkeydown = async (ev) => {
    ev.stopPropagation();
    if (ev.key === "Escape") return close();
    if (ev.key !== "Enter" || (ev.target === summary && !(ev.ctrlKey || ev.metaKey))) return;
    ev.preventDefault();
    const n = name.value.trim();
    if (!n) return;
    close();
    const alias = selected && selected !== n ? [selected] : [];
    let r;
    if (known) {
      const req = { op: "edit-entity", entity: known.entity };
      if (n !== known.name) req.name = n;
      if (kind.value !== known.kind) req.kind = kind.value;
      if (summary.value.trim() !== (known.summary || "")) req.summary = summary.value.trim();
      if (alias.length && !known.aliases.includes(alias[0])) req.add_aliases = alias;
      if (Object.keys(req).length === 2) return;
      r = await annotate(req);
    } else {
      r = await annotate({ op: "define-entity", name: n, kind: kind.value, aliases: alias, ...(summary.value.trim() ? { summary: summary.value.trim() } : {}) });
    }
    if (!r.error && !r.refused) toast(known ? `Updated ${n}` : `Added ${n}` + (summary.value.trim() ? "" : ": ask your agent to describe it"));
  };
}

// -- keyboard ---------------------------------------------------------------------------------

function onKey(ev) {
  if (ev.target.closest?.("#dock")) return;          // the terminal's keys are the program's
  if (!$("#menu").hidden) return menuKey(ev);
  if (ev.target.closest?.("input,textarea,select") && ev.key !== "Escape") return;
  if (!$("#palette").hidden || !$("#note-editor").hidden || !$("#entity-editor").hidden) return;
  const p = focusedPane();
  const k = ev.key;
  const doc = p?.kind === "document" ? p : null, web = p && !["document", "home", "files"].includes(p.kind) ? p : null;
  let handled = true;
  if (k === "Tab") { const ids = leaves(), i = ids.indexOf(p?.id); const n = ids[(i + (ev.shiftKey ? -1 : 1) + ids.length) % ids.length]; if (n) focus(n); }
  else if ((k === "j" || k === "ArrowDown") && web) web.move(1);
  else if ((k === "k" || k === "ArrowUp") && web) web.move(-1);
  else if (k === "Enter" && web && web.cursor >= 0) openFromPane(web, web.items()[web.cursor].dataset.locator, true, true);
  else if ((k === "PageDown" || (k === " " && !ev.shiftKey)) && doc) doc.page(1);
  else if ((k === "PageUp" || (k === " " && ev.shiftKey)) && doc) doc.page(-1);
  else if (k === "]" && doc) doc.step(1);
  else if (k === "[" && doc) doc.step(-1);
  else if (k === "]" && web) { if (paneExists(web.link)) callPane(web.link, "step", 1); else web.move(1); }
  else if (k === "[" && web) { if (paneExists(web.link)) callPane(web.link, "step", -1); else web.move(-1); }
  else if (k === "W" && p) post({ type: "tearoff", pane: p.id });
  else if (k === "H") openHome();
  else if (k === "m") mark();
  else if (k === "t") openPalette();
  else if (k === "N") newNote();
  else if (k === "e") entityEditor();
  else if (k === "E") cycleEntityMode();
  else if (k === "F") facetMenu($("#facet-btn"));
  else if (k === "v" && doc?.info?.layers.length > 1) { const ls = doc.info.layers; const i = ls.findIndex((l) => l.id === doc.layer); doc.open({ doc: doc.info.doc, layer: ls[(i + 1) % ls.length].id }, { quiet: true }); }
  else if (k === "f" && doc?.info) { const modes = doc.modes().filter((m) => m !== "hex" || doc.modes().length === 1); doc.setMode(modes[(modes.indexOf(doc.mode) + 1) % modes.length]); }
  else if (k.startsWith("Arrow") && doc?.mode === "grid") doc.moveCell(k, ev.shiftKey);
  else if (k === "Escape" && entityCard.pinned) entityCard.hide();
  else if (k === "Escape" && doc) { entityCard.hide(); doc.clearSelection(); }
  else if (k === "/" && doc) { const b = $(".docask", doc.head); if (b) { b.focus(); b.select(); } }
  else if (k === "?") toast("/ ask this document · j/k move · Enter open · ]/[ next/prev in the sequence, or highlight if none · Space page · m mark · t tag · N note · e entity · E show entities · F issue (facet) · v layer · f mode · Tab pane · H overview · W pane to a new window · Alt-drag region · grid: click, drag or shift-arrows to select cells");
  else if (!ev.ctrlKey && !ev.metaKey && !ev.altKey && !BUILTIN_KEYS.has(k)) {
    const def = adhoc.annotations.definitions.find((d) => d.hotkey === k);
    if (def) applyTag(def.tag); else handled = false;
  } else handled = false;
  if (handled) ev.preventDefault();
}
document.addEventListener("keydown", onKey);
// Copying cells in grid mode gives their text, tab-separated, as a spreadsheet would.
document.addEventListener("copy", (ev) => {
  const p = focusedPane();
  // in hex mode, the selected bytes' hex (the copy itself has to be made later: the bytes may need fetching)
  if (p?.mode === "hex" && p.byteSel()) {
    ev.preventDefault();
    p.byteSelText().then((t) => t ? navigator.clipboard.writeText(t).then(() => toast("Copied the bytes as hex"), () => toast("Couldn't copy"))
                                  : toast("Too many bytes to copy; ask your agent for raw hex"));
    return;
  }
  const x = p?.mode === "grid" && p.rect();
  if (!x) return;
  ev.clipboardData.setData("text/plain", p.rectText(x));
  ev.preventDefault();
});

function mark() {
  const p = focusedPane();
  if (!p) return;
  const sel = p.kind === "document" ? p.selection : null;
  if (p.kind === "document") {
    if (!sel) return toast("Select something to mark");
    p.marks.push(sel); p.drawBoxes(); toast(`Marked (${p.marks.length} in this pane)`);
  } else {
    if (!p.selected.length) return toast("Select rows to mark");
    adhoc.listMarks = [...(adhoc.listMarks || []), ...p.selected];
    toast(`Marked ${p.selected.length}`);
  }
  changed();
}

// -- talking to the host ------------------------------------------------------------------------

let changeTimer = null;
function changed() {
  clearTimeout(changeTimer);
  changeTimer = setTimeout(() => post({ type: "state", state: snapshot() }), 100);
}

function docPaneFor(cmd) {
  if (cmd.pane) {
    const p = pane(cmd.pane);
    if (!p) throw new Error("no pane " + cmd.pane);
    if (p.kind !== "document") throw new Error(`pane ${cmd.pane} is a ${p.kind} pane`);
    return p;
  }
  if (!cmd.new_pane) {
    const f = focusedPane();
    if (f?.kind === "document") return f;
    const any = adhoc.panes.find((x) => x.kind === "document");
    if (any) return any;
  }
  return addPane(new DocumentPane(newPaneId()), true);
}

const commands = {
  async open(c) {
    const p = docPaneFor(c);
    await p.open(c.loc, { view: c.view, mode: c.mode, source: "claude" });
    focus(p.id);
    return { pane: p.id };
  },
  async highlight(c) {
    const p = docPaneFor(c);
    await p.highlight(c.loc, c.label);
    return { pane: p.id };
  },
  // an entity's card (or a date's), shown at a mention of it in a document pane, as on hover
  async card(c) {
    const p = docPaneFor(c);
    let l = c.loc ? parseLoc(c.loc) : null;
    if (l && (l.doc !== p.info?.doc || (l.layer && l.layer !== p.layer))) { await p.open(l, { quiet: true }); l = parseLoc(c.loc); }
    if (!p.info) throw new Error(`pane ${p.id} shows no document`);
    await refreshAnnotations();             // an entity Claude has just defined
    await p.loadEntities();
    if (c.entity && !entityById(c.entity)) throw new Error("no entity " + c.entity);
    const e = p.ents;
    if (!e) throw new Error(`pane ${p.id}: its entities aren't shown in this mode`);
    const all = [...e.known, ...e.suggested, ...e.dates];
    const span = l?.select?.char || (!l && p.selection?.layer === e.layer ? p.selection.select?.char : null);
    const over = (x) => span && x.start < Math.max(span[1], span[0] + 1) && span[0] < x.end;
    const of = c.entity ? e.known.filter((x) => x.entities.includes(c.entity)) : all;
    let x = of.find(over) || (c.entity ? of.find((x) => p.mentionRect(x, true)) || of[0] : null);
    if (!x && c.entity) {
      // not named here: the card beside the pane's top, not at a mention
      const r = p.body.getBoundingClientRect();
      entityCard.pin(p, { known: true, entities: [c.entity], claude: true, start: -1, end: -1 }, [r.left + 24, r.top + 8]);
      return { pane: p.id, entity: c.entity, shown: "beside the document: it doesn't name the entity" };
    }
    if (!x) throw new Error(c.loc ? "no entity or date there" : "the selection is no entity or date: give an entity or --at");
    if (!p.mentionRect(x, true)) { await p.scrollTo({ select: { char: [x.start, x.end] } }); await new Promise((r) => setTimeout(r, 120)); }
    const r = p.mentionRect(x);
    entityCard.pin(p, { ...x, claude: true }, r ? [r.left, r.bottom - 14] : [innerWidth / 2, innerHeight / 3]);
    return { pane: p.id, ...(x.isDate ? { date: x.resolved } : { entity: c.entity || x.entities?.[0] || null }),
             mention: { doc: p.info.doc, layer: e.layer, select: { char: [x.start, x.end] } }, text: e.cps.slice(x.start, x.end).join("") };
  },
  // take the user to a room of an explore map (when they ask to be taken there)
  async "explore-go"(c) {
    const p = pane(c.pane);
    if (!p?.rooms) throw new Error("no explore map in pane " + c.pane);
    if (!p.roomSection(c.room)) throw new Error("no room " + c.room + " in the map shown");
    reveal(p.id);
    p.showRoom(c.room);
    return { pane: p.id, ...p.exploreState() };
  },
  async "clear-highlights"(c) {
    for (const p of c.pane ? [pane(c.pane)] : adhoc.panes) if (p?.kind === "document") p.clearHighlights();
    return {};
  },
  async sequence(c) {
    const p = docPaneFor(c);
    p.sequence = { items: c.locs, position: 0, from: null };
    prefetch(c.locs.slice(1, 4));
    if (c.locs.length) await p.open(c.locs[0], { source: "claude" });
    return { pane: p.id };
  },
  async pane(c) {
    if (c.update) {
      const p = pane(c.update);
      if (!p || ["document", "home", "files"].includes(p.kind)) throw new Error("no web pane " + c.update);
      p.sequence = c.sequence || null;
      if (c.source) p.source = c.source;
      if (c.title) { p._title = c.title; $(".pane-title", p.head).textContent = c.title; }
      p.load(c.content);
      return { pane: p.id };
    }
    const p = addPane(new WebPane(newPaneId(), c.kind || "custom", c.content, c.title), true);
    p.sequence = c.sequence || null;
    p.source = c.source || null;          // the file it was drawn from (a page's .md, a list's .jsonl), for "this"
    if (c.preview_new) {
      const d = addPane(new DocumentPane(newPaneId()), false, { beside: p.id });
      p.link = d.id;
    } else if (c.link) {
      if (paneKind(c.link) !== "document") throw new Error("can only link to a document pane");
      p.link = c.link;
    }
    renderTabs();
    return { pane: p.id, preview: p.link };
  },
  async close(c) { closePane(c.pane); return {}; },
  async home() { return { pane: openHome().id }; },
  // the Files pane; with names, those just handed over are marked
  async files(c) {
    const f = openFiles();
    if (c.names?.length) f.flash(c.names);
    return { pane: f.id };
  },
  // moving a pane to another window: taken out of this one, put into that one
  async detach(c) {
    const p = pane(c.pane);
    if (!p) throw new Error("no pane " + c.pane);
    const spec = p.spec();
    closePane(p.id, true);
    return spec;
  },
  async adopt(c) {
    const s = c.spec;
    let p;
    if (s.kind === "document") {
      p = addPane(new DocumentPane(s.id), true);
      if (s.doc) {
        await p.open({ doc: s.doc, layer: s.layer }, { mode: s.mode, quiet: true });
        Object.assign(p, { sequence: s.sequence, marks: s.marks || [], highlights: s.highlights || [], selection: s.selection });
        p.hlCur = p.highlights[s.current_highlight] || null;
        p.drawBoxes();
        p.renderHighlights();
        const v = s.visible || {};
        const at = v.page ? { page: v.page[0] } : v.char ? { char: v.char } : v.rows ? { sheet: v.sheet, cells: "A" + v.rows[0] } : null;
        if (at) await p.scrollTo({ select: at });
        p.updateStatus();
      }
    } else if (s.kind === "home") {
      p = addPane(new HomePane(s.id), true);
    } else if (s.kind === "files") {
      p = addPane(new FilesPane(s.id), true);
    } else if (s.kind === "suggest" && s.facet) {
      p = addPane(new SuggestPane(s.id, s.facet), true);
    } else {
      p = addPane(new WebPane(s.id, s.kind, s.content, s.title), true);
      Object.assign(p, { link: s.link, sequence: s.sequence, form: s.form || {}, recipe: s.recipe || null });
    }
    renderTabs();
    return { window: adhoc.window, pane: p.id };
  },
  // how the window's tabs are shown: one at a time ("tabs"; "single" is the same), or all tiled
  async layout(c) {
    if (!["tabs", "single", "split-v", "split-h", "grid"].includes(c.layout)) throw new Error("layout is tabs, split-v, split-h or grid");
    adhoc.tile = c.layout === "tabs" || c.layout === "single" ? null : c.layout; renderTabs(); return {};
  },
  // a pane above the chat (#130), or back with the documents
  async side(c) {
    if (c.back) { if (!adhoc.side) return { note: "no pane is above the chat" }; const id = adhoc.side; fromSide(); return { back: id }; }
    if (!pane(c.pane)) throw new Error("no pane " + c.pane);
    if (pane(c.pane).kind === "home") throw new Error("the Overview stays with the documents");
    if (!hasDock()) throw new Error("the chat isn't in this window: there is no room above it");
    toSide(c.pane);
    return { above_chat: c.pane };
  },
  async state() { return snapshot(); },
  async this() { return thisOf(); },
  // Where something is on screen, for scripted screenshots (tools/screenshots); the host
  // answers it only when started with --test-hooks. By {selector}, {text} (the smallest
  // stretch of text containing it, inside the selector's matches if both), or both;
  // within {pane} if given; {nth} picks among the matches in document order, and
  // {scroll: true} scrolls it to the middle of its pane first. Returns its box in the
  // window's CSS pixels, and how many matched.
  async locate(c) { return locate(c); },
  async selection() {
    const p = focusedPane();
    const entity = p?.kind === "document" ? p.selectionEntity() : null;
    const date = p?.kind === "document" ? p.selectionDate() : null;
    return { pane: p?.id ?? null, selection: p ? (p.kind === "document" ? p.selection : p.state().selection) : null,
             ...(entity ? { entity } : {}), ...(date ? { date } : {}), marks: p?.marks || adhoc.listMarks || [],
             ...(adhoc.facet ? { facet: adhoc.facet } : {}) };
  },
  // the issue to show (a facet), or none: what isn't filed under it is dimmed
  async facet(c) {
    const f = c.facet || null;
    if (f && !(adhoc.annotations.facets || []).some((x) => x.facet === f)) throw new Error(`no facet ${f}; ann facets lists them`);
    setFacet(f, true);
    return { facet: f };
  },
  async "clear-marks"(c) {
    for (const p of adhoc.panes) if (!c.pane || p.id === c.pane) { if (p.marks) { p.marks = []; p.drawBoxes(); } }
    adhoc.listMarks = [];
    return {};
  },
};

// -- locate (scripted screenshots only) -------------------------------------------------------

// A pane named by its ID ("p2"), or described: {kind, title, nth}. kind is the pane's kind
// (document, list, timeline, graph, custom, home, files), title a part of its title; nth picks
// among the matches in the order they opened, the newest by default (-1).
function findPane(spec) {
  if (typeof spec === "string") return pane(spec);
  const t = (p) => ($(".pane-title", p.root)?.textContent || "").trim();
  const hits = adhoc.panes.filter((p) => (!spec.kind || p.kind === spec.kind) &&
    (!spec.title || t(p).toLowerCase().includes(String(spec.title).toLowerCase())));
  const p = hits.at(spec.nth ?? -1);
  if (!p) throw new Error(`no pane like ${JSON.stringify(spec)}; the panes: ` +
    adhoc.panes.map((x) => `${x.id} ${x.kind} "${t(x)}"`).join(", "));
  return p;
}

function locate(c) {
  const scope = c.pane ? findPane(c.pane)?.root : document.body;
  if (!scope) throw new Error("no pane " + JSON.stringify(c.pane));
  if (!c.selector && !c.text) throw new Error("locate needs a selector or text");
  const norm = (s) => s.replace(/\s+/g, " ").trim();
  const want = c.text ? norm(c.text) : null;
  // the scope and every frame inside it, with where each frame's viewport is in the window
  const roots = [];
  const visit = (root, ox, oy) => {
    roots.push({ root, ox, oy });
    for (const f of root.querySelectorAll("iframe")) {
      const d = f.contentDocument;
      if (!d?.body) continue;
      const r = f.getBoundingClientRect();
      visit(d.body, ox + r.left + f.clientLeft, oy + r.top + f.clientTop);
    }
  };
  visit(scope, 0, 0);
  const found = [];       // {rect, node, ox, oy}
  for (const { root, ox, oy } of roots) {
    const within = c.selector ? [...root.querySelectorAll(c.selector)] : [root];
    if (c.selector && root.matches?.(c.selector)) within.unshift(root);
    for (const e of within) {
      if (!want) { found.push({ node: e, ox, oy }); continue; }
      // text in one text node: the exact stretch; else the smallest element holding it
      let hit = false;
      const tw = e.ownerDocument.createTreeWalker(e, NodeFilter.SHOW_TEXT);
      for (let t = tw.nextNode(); t; t = tw.nextNode()) {
        const i = t.data.indexOf(c.text);
        if (i < 0) continue;
        const range = e.ownerDocument.createRange();
        range.setStart(t, i); range.setEnd(t, i + c.text.length);
        found.push({ node: range, el: t.parentElement, ox, oy });
        hit = true;
      }
      if (hit) continue;
      let best = null;
      for (const d of [e, ...e.querySelectorAll("*")]) {
        if (norm(d.textContent || "").includes(want) && (!best || best.contains(d))) best = d;
      }
      if (best) found.push({ node: best, ox, oy });
    }
  }
  const box = (f) => {
    const r = f.node.getBoundingClientRect();
    return { x: r.left + f.ox, y: r.top + f.oy, width: r.width, height: r.height };
  };
  const shown = (f) => {
    const b = box(f);
    return b.width > 0 && b.height > 0 && b.x + b.width > 0 && b.y + b.height > 0 && b.x < innerWidth && b.y < innerHeight;
  };
  const pool = c.scroll ? found.filter((f) => { const b = box(f); return b.width > 0 && b.height > 0; }) : found.filter(shown);
  const f = pool.at(c.nth || 0);        // negative: from the end
  if (!f) throw new Error(`nothing matches ${JSON.stringify({ selector: c.selector, text: c.text, pane: c.pane })}` +
                          (found.length ? ` on screen (${found.length} elsewhere; scroll: true brings one into view)` : ""));
  if (c.scroll) (f.el || f.node).scrollIntoView({ block: "center", inline: "nearest" });
  const b = box(f);
  return { ...b, cx: b.x + b.width / 2, cy: b.y + b.height / 2, count: pool.length, dpr: devicePixelRatio };
}

adhoc.command = async (seq, cmd) => {
  let result;
  try {
    const fn = commands[cmd.cmd];
    if (!fn) throw new Error("unknown command " + cmd.cmd);
    result = await fn(cmd);
  } catch (e) {
    result = { error: String(e.message || e) };
  }
  // the host learns this window's panes before the result, so the next command finds them
  post({ type: "state", state: snapshot() });
  post({ type: "result", seq, result });
  changed();
};
adhoc.config = (c) => {
  adhoc.user = c.user; adhoc.window = c.window || "w1";
  if (c.test_hooks) {             // scripted screenshots (tools/screenshots): a steady terminal cursor
    adhoc.testHooks = true;
    if (window.adhocTerm?.term) window.adhocTerm.term.options.cursorBlink = false;
  }
  // the first window opens on the overview; the agent's commands then open panes beside it
  if (adhoc.window === "w1" && !adhoc.panes.length) {
    openHome();
    // and what the session asked for (--open), such as the demo's explore map
    if (c.open?.length === 2) openPane(c.open[0], c.open[1], null, ["--by", adhoc.user]);
  }
};
adhoc.elsewhere = (map) => { adhoc.elsewhereMap = map; };
// a limited copy's original finished fetching: whoever waits for it looks again
adhoc.fetched = (msg) => {
  for (const done of [...(fetchWaiters.get(msg.content) || [])]) done(msg.state);
};
adhoc.visited = (entry) => {
  adhoc.history.push(entry);
  if (adhoc.history.length > 1000) adhoc.history.shift();
  for (const p of adhoc.panes) p.markVisited?.();
};
adhoc.relayed = (id, method, args) => { if (RELAYABLE.has(method)) Promise.resolve(pane(id)?.[method]?.(...args)).then(changed); };

// The annotation log changes from outside (Claude, through its API), so look again now and then.
setInterval(refreshAnnotations, 2000);
entityCard.init();
refreshAnnotations();
refreshCandidates(true);
// The session's terminal, when the viewer runs Claude Code itself (adhoc open
// --terminal window): beside the documents, or in a window of its own.
adhocTerm.init({
  title: "Claude Code",
  buttons: (info) => [info.alone
    ? { label: "⇲", title: "Put Claude Code back beside the documents", onclick: () => post({ type: "term-move", to: "back" }) }
    : { label: "⇱", title: "Move Claude Code to a window of its own", onclick: () => post({ type: "term-move", to: "window" }) }],
  onLayout: () => { dockLayout(); positionPanes(); },
});
renderTabs();
post({ type: "ready" });
