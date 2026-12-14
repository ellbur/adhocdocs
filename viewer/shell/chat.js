// The OpenCode chat dock: a plain-text conversation with the optional
// integrated agent harness (agent.rs). The host owns the authenticated HTTP
// connection to `opencode serve` inside the session; this file only renders
// events and sends actions over IPC. There is no HTML or markdown rendering
// in v1: every user and assistant string is inserted as text. What the agent
// shows with `view … --inline` (#129) is drawn by shell.js, as a pane is.
//
// The page provides #dock and #dock-split, and the host calls
// adhocChat.attach(info), event(ev), response(req, result), exited(...), and
// confirmClose(...). shell.js uses adhocChat.paste(paths) for dropped files.

(() => {
  const post = (msg) => window.ipc.postMessage(JSON.stringify(msg));
  const mk = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
    }
    e.append(...kids.flat().filter((k) => k != null && k !== false));
    return e;
  };
  const textOf = (v) => (typeof v === "string" ? v : v == null ? "" : JSON.stringify(v));
  const layout = () => { try { window.dockLayout?.(); window.positionPanes?.(); } catch {} };

  // how long "starting OpenCode…" shows alone before the connection error is shown too
  const STARTING_QUIET_MS = 20000;
  const S = {
    active: false, info: {}, session: null, sessions: [], turns: new Map(), toolLines: new Map(),
    statusLines: new Map(), toolCommands: new Map(), busy: false, connected: false, startingSince: 0, req: 0, pending: new Map(),
    loadingSessions: false, sent: new Set(),
  };

  function request(type, fields = {}) {
    const req = ++S.req;
    return new Promise((resolve) => {
      S.pending.set(req, resolve);
      post({ ...fields, type, req });
    });
  }

  function status(text, bad = false) {
    const el = document.querySelector("#dock .dock-status");
    if (el) { el.textContent = text; el.classList.toggle("bad", bad); }
  }

  function note(key, text) {
    if (!text) S.statusLines.delete(key);
    else S.statusLines.set(key, text);
    renderStatus();
  }

  function renderStatus() {
    const box = document.querySelector("#dock .chat-status");
    if (!box) return;
    const lines = [...S.statusLines.entries()].slice(-8);
    box.replaceChildren(...lines.map(([k, text]) => mk("div", { class: "chat-status-line", "data-key": k }, text)));
  }

  function nearBottom(el) {
    return el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }

  function scrollSoon() {
    const t = document.querySelector("#dock .chat-transcript");
    if (t) requestAnimationFrame(() => { t.scrollTop = t.scrollHeight; });
  }

  function turn(kind, id, text) {
    const transcript = document.querySelector("#dock .chat-transcript");
    if (!transcript) return null;
    let t = id ? S.turns.get(id) : null;
    if (!t) {
      const body = mk("div", { class: "chat-text" });
      const root = mk("div", { class: `chat-turn ${kind}` }, mk("div", { class: "chat-who" }, kind === "user" ? "You" : "Agent"), body);
      transcript.append(root);
      t = { root, body, text: "" };
      if (id) S.turns.set(id, t);
    }
    if (text != null) { t.text = text; t.body.textContent = text; }
    scrollSoon();
    return t;
  }

  // Something the agent showed in the chat (#129): a shell command's output with {"inline": ID}
  // (view.py: save_inline). The element goes where the command ran, after what was said before it.
  const INLINE = /"inline":\s*"(i_[0-9a-f]{16})"/;
  function inlineId(command, content) {
    if (!/\bview\b/.test(command || "") || !/--inline\b/.test(command || "")) return null;
    const text = (content || []).filter((c) => c?.type === "text").map((c) => c.text).join("\n");
    return INLINE.exec(text)?.[1] || null;
  }
  function showInline(id) {
    const transcript = document.querySelector("#dock .chat-transcript");
    if (!transcript || !id || transcript.querySelector(`[data-inline="${id}"]`)) return;
    const slot = mk("div", { class: "chat-turn inline", "data-inline": id }, mk("div", { class: "chat-who" }, "Agent"),
                    mk("div", { class: "ci-wait" }, "…"));
    transcript.append(slot);
    const stick = nearBottom(transcript);
    if (stick) scrollSoon();
    request("chat-inline", { id }).then((r) => {
      if (r?.error || !r?.content) { slot.lastChild.textContent = "(not shown: " + textOf(r?.error || "no content") + ")"; return; }
      slot.lastChild.replaceWith(window.adhoc?.inlineElement ? window.adhoc.inlineElement(r) : mk("div", {}, r.title || id));
      if (stick) scrollSoon();
    });
  }

  function appendDelta(id, delta) {
    const t = turn("assistant", id, null) || turn("assistant", id, "");
    t.text += delta;
    t.body.textContent = t.text;
    scrollSoon();
  }

  function toolSummary(input) {
    if (!input || typeof input !== "object") return textOf(input).slice(0, 160);
    for (const k of ["command", "filePath", "path", "pattern", "query", "url", "description"]) {
      if (typeof input[k] === "string") return input[k].slice(0, 180);
    }
    return JSON.stringify(input).slice(0, 180);
  }

  function renderSessions() {
    const sel = document.querySelector("#dock .chat-session");
    if (!sel) return;
    sel.replaceChildren(...S.sessions.map((s) => mk("option", { value: s.id, selected: s.id === S.session }, s.title || "New chat")));
    if (S.session && !S.sessions.some((s) => s.id === S.session)) {
      sel.append(mk("option", { value: S.session, selected: true }, S.session));
    }
  }

  async function refreshSessions() {
    if (S.loadingSessions) return;
    S.loadingSessions = true;
    try {
      const r = await request("chat-sessions");
      const list = r?.data?.data;
      if (!Array.isArray(list)) {
        if (r?.error && S.connected) note("sessions", "Sessions: " + textOf(r.error).slice(0, 200));
        return;
      }
      S.sessions = list;
      renderSessions();
      if (!S.session && list.length) await selectSession(list[0].id);
      else if (!S.session && !list.length && S.connected) await newSession();
    } finally {
      S.loadingSessions = false;
    }
  }

  async function selectSession(id) {
    if (!id) return;
    S.session = id;
    S.turns.clear();
    S.toolLines.clear();
    S.toolCommands.clear();
    S.statusLines.clear();
    const transcript = document.querySelector("#dock .chat-transcript");
    transcript?.replaceChildren();
    renderIntro();
    renderSessions();
    renderStatus();
    const r = await request("chat-load", { session: id });
    if (S.session !== id) return;
    const messages = r?.data?.data;
    if (!Array.isArray(messages)) {
      if (r?.error) note("load", "Could not load this conversation: " + textOf(r.error).slice(0, 200));
      return;
    }
    // newest first from the host (the newest 200): in order here
    for (const m of [...messages].reverse()) {
      if (m.type === "user") turn("user", m.id, m.text || "");
      else if (m.type === "assistant") {
        const text = (m.content || []).filter((c) => c.type === "text").map((c) => c.text).join("\n");
        if (text) turn("assistant", m.id, text);
        for (const c of m.content || []) {
          if (c.type === "tool" && c.state?.status === "completed") showInline(inlineId(c.state.input?.command, c.state.content));
        }
      }
    }
    scrollSoon();
  }

  async function newSession() {
    const r = await request("chat-new");
    const info = r?.data?.data;
    if (!info?.id) {
      note("new", "Could not start a chat: " + textOf(r?.error || "no session").slice(0, 200));
      return;
    }
    S.sessions = [info, ...S.sessions.filter((s) => s.id !== info.id)];
    await selectSession(info.id);
  }

  async function send() {
    const box = document.querySelector("#dock .chat-input textarea");
    const text = box?.value || "";
    if (!text.trim()) return;
    if (!S.session) {
      await newSession();
      if (!S.session) return;
    }
    box.value = "";
    S.sent.add(text);
    turn("user", null, text);
    S.busy = true;
    status("working…");
    const r = await request("chat-send", { session: S.session, text });
    if (r?.error) {
      note("send", "Not sent: " + textOf(r.error).slice(0, 300));
      S.busy = false;
      status("send failed", true);
    }
  }

  // The session's banner (--banner: the demo's welcome) as the chat's first message, in every
  // conversation
  function renderIntro() {
    const transcript = document.querySelector("#dock .chat-transcript");
    const text = (S.info.banner || "").trim();
    if (!transcript || !text || transcript.querySelector(".chat-turn.intro")) return;
    transcript.prepend(mk("div", { class: "chat-turn intro" }, mk("div", { class: "chat-text" }, text)));
  }

  // small icons for the input's buttons
  const ICON = {
    send: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 13V3M3.5 7.5 8 3l4.5 4.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    stop: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="4" y="4" width="8" height="8" rx="1.5" fill="currentColor"/></svg>',
  };
  function iconButton(name, cls, title, onclick) {
    const b = mk("button", { class: "chat-icon " + cls, title, "aria-label": title, onclick });
    b.innerHTML = ICON[name];
    return b;
  }

  const C = {
    get active() { return S.active; },

    attach(info = {}) {
      S.info = info || {};
      S.active = true;
      S.turns.clear();
      S.statusLines.clear();
      const dock = document.getElementById("dock");
      const transcript = mk("div", { class: "chat-transcript", role: "log", "aria-live": "polite" });
      const input = mk("textarea", { rows: "3", placeholder: "Ask your agent about this matter…", spellcheck: "true" });
      const sendBtn = iconButton("send", "primary", "Send (Enter; Shift+Enter for a new line)", send);
      const stopBtn = iconButton("stop", "", "Stop: interrupt the current turn", async () => {
        if (!S.session) return;
        status("interrupting…");
        const r = await request("chat-interrupt", { session: S.session });
        if (r?.error) note("interrupt", "Could not interrupt: " + textOf(r.error).slice(0, 200));
      });
      const sessionSel = mk("select", { class: "chat-session", "aria-label": "Conversation",
        onchange: (ev) => selectSession(ev.target.value) });
      // in a browser there are no other windows to move it to
      const web = document.documentElement.classList.contains("adhoc-web");
      const tools = mk("span", { class: "dock-tools" },
        mk("button", { class: "icon-btn", title: "New chat", onclick: () => newSession() }, "＋"),
        web ? "" : mk("button", { class: "icon-btn", title: info.alone ? "Put the chat back beside the documents" : "Move the chat to a window of its own",
          onclick: () => post({ type: "term-move", to: info.alone ? "back" : "window" }) }, info.alone ? "⇲" : "⇱"));
      (document.getElementById("dock-main") || dock).replaceChildren(
        mk("div", { class: "dock-head" },
          sessionSel,
          mk("span", { class: "dock-status" }, "starting…"),
          tools),
        transcript,
        mk("div", { class: "chat-status" }),
        mk("div", { class: "chat-input" }, input, mk("div", { class: "chat-input-buttons" }, sendBtn, stopBtn)),
        mk("div", { class: "dock-dialog", hidden: true }));
      dock.hidden = false;
      document.body.classList.add("has-dock");
      const split = document.getElementById("dock-split");
      if (split) split.hidden = false;
      const w = (() => { try { return localStorage.getItem("adhoc.dockWidth"); } catch { return null; } })();
      if (w) dock.style.width = w;
      layout();
      input.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); }
      });
      input.focus();
      renderIntro();
      renderSessions();
      renderStatus();
      post({ type: "chat-ready" });
      refreshSessions();
    },

    detach() {
      S.active = false;
      const dock = document.getElementById("dock");
      (document.getElementById("dock-main") || dock).replaceChildren();
      dock.hidden = true;
      document.body.classList.remove("has-dock");
      const split = document.getElementById("dock-split");
      if (split) split.hidden = true;
      layout();
    },

    // An answer to a request this pane made (sessions, messages, send, …).
    response(req, result) {
      const resolve = S.pending.get(req);
      if (resolve) { S.pending.delete(req); resolve(result); }
    },

    event(ev) {
      if (!ev || !ev.type) return;
      const d = ev.data || {};
      switch (ev.type) {
        case "adhoc.ready":
          S.connected = true;
          S.startingSince = 0;
          note("connection", "");
          status("connected");
          refreshSessions();
          break;
        case "adhoc.connection":
          S.connected = d.state === "connected";
          if (S.connected) note("connection", "");
          status(S.connected ? "connected" : "reconnecting…", !S.connected);
          if (S.connected) refreshSessions();
          break;
        case "adhoc.status":
          status(d.state === "starting" ? "starting your agent…" : "reconnecting…");
          // While `opencode serve` starts, its socket isn't there yet: that's expected, so
          // the error is shown only if it's still starting after a while.
          if (d.state === "starting") {
            S.startingSince ||= Date.now();
            if (Date.now() - S.startingSince < STARTING_QUIET_MS) break;
          }
          if (d.error) note("connection", textOf(d.error).slice(0, 240));
          break;
        case "session.created":
          refreshSessions();
          break;
        case "session.text.delta":
          if (d.sessionID === S.session) appendDelta(d.assistantMessageID, d.delta || "");
          break;
        case "session.text.ended":
          if (d.sessionID === S.session && d.text != null) {
            const t = S.turns.get(d.assistantMessageID);
            if (t) { t.text = d.text; t.body.textContent = d.text; } else turn("assistant", d.assistantMessageID, d.text);
          }
          break;
        case "session.tool.called": {
          if (d.sessionID !== S.session) break;
          const line = `tool ${d.id}: ${toolSummary(d.input)}`;
          S.toolLines.set(d.id, line);
          if (typeof d.input?.command === "string") S.toolCommands.set(d.id, d.input.command);
          note("tool:" + d.id, line);
          break;
        }
        case "session.tool.progress":
          if (d.sessionID === S.session && S.toolLines.has(d.id)) note("tool:" + d.id, S.toolLines.get(d.id) + " …");
          break;
        case "session.tool.success":
          if (d.sessionID === S.session) {
            note("tool:" + d.id, (S.toolLines.get(d.id) || `tool ${d.id}`) + " — done");
            showInline(inlineId(S.toolCommands.get(d.id), d.content));
          }
          break;
        case "session.tool.failed":
          if (d.sessionID === S.session) note("tool:" + d.id,
            (S.toolLines.get(d.id) || `tool ${d.id}`) + " — failed: " + (d.error?.message || "error"));
          break;
        case "experimental.job.updated": {
          const j = d.info || {};
          if (j.sessionID && j.sessionID !== S.session) break;
          const label = j.kind === "subagent" ? `reader ${j.agent || ""}` : j.kind === "shell" ? "background command" : j.kind || "job";
          note("job:" + j.id, `${label}: ${j.description || j.title || j.command || ""} — ${j.status || ""}`);
          break;
        }
        case "session.retry.scheduled":
          if (d.sessionID === S.session) note("retry", `retrying (attempt ${d.attempt}): ${d.error?.message || ""}`);
          break;
        case "session.compaction.started":
          if (d.sessionID === S.session) note("compaction", "compacting the conversation…");
          break;
        case "session.compaction.ended":
          if (d.sessionID === S.session) note("compaction", "");
          break;
        case "session.execution.started":
          if (d.sessionID === S.session) { S.busy = true; status("working…"); }
          break;
        case "session.execution.succeeded":
        case "session.execution.interrupted":
          if (d.sessionID === S.session) {
            S.busy = false; status("connected");
            note("retry", ""); note("error", "");
            refreshSessions();
          }
          break;
        case "session.execution.failed":
          if (d.sessionID === S.session) {
            S.busy = false;
            status("error", true);
            note("error", d.error?.message || "The turn failed.");
          }
          break;
        case "session.idle":
          if (d.sessionID === S.session) { S.busy = false; status("connected"); }
          break;
        case "permission.asked":
          note("permission", `Permission requested: ${d.action || ""} ${(d.resources || []).join(", ")}`);
          break;
        default:
          break;
      }
    },

    // A question the documents' side suggests (the overview's "Ask:"): it goes into the
    // draft, for the user to send. False when there's no chat box to put it in.
    draft(text) {
      const box = document.querySelector("#dock .chat-input textarea");
      if (!box || box.disabled || !box.offsetParent) return false;
      box.value = text;
      box.focus();
      box.setSelectionRange(text.length, text.length);
      return true;
    },

    // Loose files dropped on the chat pane: their paths go into the draft.
    paste(paths) {
      const box = document.querySelector("#dock .chat-input textarea");
      if (!box || !paths?.length) return;
      const add = paths.map((p) => (/^[\w@%+=:,./-]+$/.test(p) ? p : "'" + p.replace(/'/g, "'\\''") + "'")).join(" ") + " ";
      box.value = box.value ? box.value.replace(/\s*$/, " ") + add : add;
      box.focus();
    },

    // The window is being closed while the agent runs: ask first (as term.js).
    confirmClose(text, choices) {
      const box = document.querySelector("#dock .dock-dialog");
      if (!box) return post({ type: "term-close", action: "end" });
      box.replaceChildren(mk("p", {}, text), mk("div", { class: "row" }, ...(choices || []).map((c) =>
        mk("button", { class: c.primary ? "primary" : "", onclick: () => {
          box.hidden = true;
          if (c.action !== "cancel") post({ type: "term-close", action: c.action });
        } }, c.label))));
      box.hidden = false;
      box.querySelector("button")?.focus();
    },

    exited(code, message) {
      S.busy = false;
      status(code ? `ended (exit ${code})` : "ended", !!code);
      if (message) note("exit", message);
      const box = document.querySelector("#dock .chat-input textarea");
      if (box) box.disabled = true;
    },
  };

  window.adhocChat = C;
})();