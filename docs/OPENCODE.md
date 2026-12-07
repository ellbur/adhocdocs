# Integrated Agent Harness (OpenCode)

*Status: v1 runs: a live session in the viewer (Dec 2026) answered prompts, ran tools and reopened its conversations. The three container-level checks below are still to be done one by one.*

adhocdocs currently relies entirely on vanilla Claude Code running inside a
container ([CONTAINER.md](CONTAINER.md)), embedded in the viewer as a
pseudo-terminal with `xterm.js` ([VIEWER.md](VIEWER.md#claude-code-in-the-viewer)).
That setup has real strengths: Claude Code's agent loop, tools and subagents
are strong, and users can use a Claude subscription. It also has two limits:

1. **Terminal-only interface.** Everything goes through Claude Code's terminal
   UI.
2. **No GUI-driven prompting.** Under Anthropic's Consumer Terms, we cannot
   synthesize prompts or drive Claude Code from viewer events (button clicks,
   selections, overview suggestions).

This document describes adding an **optional, integrated agent harness** based
on [OpenCode](https://opencode.ai) (MIT), while keeping vanilla Claude Code as
an unmodified option. The first version is strictly **text in/out**—feature
parity with Claude Code inside our own viewer pane—so we can validate the
architecture before adding GUI-driven inputs.

## Why OpenCode

We surveyed open-source coding-agent harnesses (OpenCode, OpenHands Software
Agent SDK, LangChain Deep Agents, Goose/`oi-kit`, Pi, and Codex CLI) against
two features that not every agent system gets right:

1. **Subagents** with isolated contexts, custom instructions and permissions
   (matching `container/agents/reader.md`).
2. **Asynchronous commands** where the agent launches a background command,
   sees that it is still running, and is notified when it completes rather than
   polling.

OpenCode is the only mature, OSI-open-source, model-agnostic harness that
provides both out of the box—non-blocking subagents (resumable by session ID)
and `background: true` shell commands with job tracking and completion
notifications—together with a client-server HTTP + SSE API designed for custom
UIs (including synthetic messages and live context entries for future GUI
integration).

## Scope of v1

- **Text in/out only.** No GUI-event prompt synthesis yet.
- **Anthropic API only.** Eliminates model differences as a variable while we
  prove out the harness and UI. Multi-provider support can follow later through
  the same gateway pattern.
- **OpenCode inside the container; API keys outside.** Every tool call runs in
  the container's isolated environment, and raw API keys never enter the
  container.
- **Side-by-side with vanilla Claude Code.** Both `claude` and `opencode` live
  in the same session image; the user chooses which one to open a matter with.
  Claude Code's path (`claude-home/`, `proxy.py`, `signin.sock`, `xterm.js`)
  remains untouched.
- **Naming deferred.** Internal identifiers that currently say `claude`
  (`ann` authorship, `workspace/files/from-claude/`) stay as they are in v1 so
  nothing downstream breaks, and will be generalized later.

## Architecture

```
 user's machine
 ┌─────────────────────────────────────────────────────────────────────────┐
 │ launcher (launcher.js)          Anthropic API key -> host secrets file  │
 │                                                                         │
 │ LLM gateway (host, asyncio)     ann API, viewer, audit API              │
 │  • injects x-api-key            ▲                                       │
 │  • streams HTTPS <-> HTTP       │ Unix sockets (or bridge on Win/macOS) │
 │  • logs calls to audit/         │                                       │
 │       ▲                         │                                       │
 │       │ llm.sock                │   ┌─────────────────────────────────┐ │
 │       │ (HTTP only)             │   │ container: one matter, --net none│ │
 │       └─────────────────────────┼───┤  relay 127.0.0.1:3129->llm.sock │ │
 │                                 │   │  relay svc-opencode.sock->:P    │ │
 │ adhoc-viewer (Rust + wry)       │   │  opencode serve (127.0.0.1:P)   │ │
 │  • agent.rs ◄───────────────────┼───┼── /etc/opencode/ (ro config,    │ │
 │    - SSE thread -> EventLoop    │   │    reader.md, audit plugin)     │ │
 │    - IPC -> HTTP + Basic auth   │   │  <matter>/opencode-home (rw)    │ │
 │  • shell/chat.js in #dock       │   │  store/, annotations/, work/ ro │ │
 │                                 │   └─────────────────────────────────┘ │
 └─────────────────────────────────────────────────────────────────────────┘
```

### Host-side Anthropic LLM gateway

The existing `proxy.py` is a TLS-passthrough `CONNECT` proxy: it never decrypts
HTTPS, so it cannot inject credentials. For OpenCode sessions, the launcher
starts a small **host-side HTTP→HTTPS reverse proxy** (`llm_gateway.py`, stdlib
`asyncio` + `ssl`, no new Python dependencies) instead of `proxy.py` and
`signin.sock`:

- **Transport:** Listens on `<sockets>/llm.sock` (and added to `BRIDGED` in
  `container.py` so Windows and macOS work through `bridge.py`). Inside the
  container, `adhocdocs.proxy relay 127.0.0.1:3129 /run/adhoc/llm.sock` exposes
  it on loopback, reusing the same relay pattern already used for `--api-socket`
  in `container.py`.
- **Credential injection:** Strips any placeholder `x-api-key` header sent by
  the container, inserts the real Anthropic key from the host store, and
  forwards over TLS to `https://api.anthropic.com`.
- **Streaming:** Streams response bytes and SSE chunks as they arrive without
  buffering.
- **Network lockdown:** Because all model traffic goes through `llm.sock`, the
  OpenCode session needs no general `HTTPS_PROXY` at all. The container runs
  with `--network none` and has zero outbound access except the Anthropic API
  endpoint the host gateway forwards to.
- **Audit:** Logs each request and response summary (path, status, bytes each
  way, duration) directly to `<matter>/audit/` (`source: gateway`), outside the
  container's reach.

### Viewer ↔ OpenCode transport

`opencode serve --hostname 127.0.0.1 --port <P>` listens on loopback TCP and
requires HTTP Basic auth (`opencode:<OPENCODE_PASSWORD>`). Because the container
has `--network none`, its ports cannot be published directly.

- **Container→host socket:** A small relay inside the container listens on
  `/run/adhoc/svc-opencode.sock` and forwards to `127.0.0.1:<P>`. Reusing the
  `svc-*.sock` convention means **Windows and macOS already reach it through
  `bridge.py` (`svc.endpoint`)** with no new bridge protocol.
- **Rust proxy in `adhoc-viewer` (`viewer/src/agent.rs`):** The viewer's
  `adhoc:` custom protocol (`protocol.rs`) returns buffered `Vec<u8>` responses
  and cannot stream SSE. Instead, `agent.rs` follows the same event-loop model
  as `term.rs`:
  - A background Rust thread dials `svc-opencode.sock` via `endpoint.rs`
    (`connect_service`), opens `GET /api/event` with Basic auth, and pushes
    parsed SSE events into `tao`'s `EventLoopProxy<UserEvent::AgentEvent>` →
    `window.agent.event(ev)` in JS.
  - Chat actions from `viewer/shell/chat.js` (send prompt, interrupt, list /
    create / resume session, fetch messages) go over `window.ipc.postMessage`,
    and Rust issues the HTTP/1.1 requests to `svc-opencode.sock` with the Basic
    auth header.
  - `OPENCODE_PASSWORD` is generated randomly per session on the host, passed
    to the container and `adhoc-viewer` via environment variable, and never
    exposed to JS. This avoids CORS, WebKitGTK/WebView2 `EventSource` auth
    quirks, and any new Rust HTTP client dependencies.
- **Lifecycle:** After starting the container, the host waits for
  `GET /api/info` to answer before marking the chat pane ready. Closing the
  viewer window tears down the container and host services, matching `term.rs`.

## API keys

- **Scope:** Stored per OS user account on the host (not per matter).
- **Storage:** A host-only file in the user's config directory
  (`$XDG_CONFIG_HOME/adhocdocs/secrets.json` on Linux/macOS,
  `%LOCALAPPDATA%\adhocdocs\secrets.json` on Windows), created with `0600`
  permissions on POSIX. Never stored inside `<matter>/` (which can be synced:
  [SYNC.md](SYNC.md)) and never stored in WebView `localStorage`.
  `ANTHROPIC_API_KEY` in the host environment works as a fallback when no key
  is saved.
- **CLI entry:** `adhoc key set anthropic` reads the key from stdin (never a
  command-line argument, so it does not appear in `ps` or logs);
  `adhoc key status` reports whether a key is configured (never prints the key);
  `adhoc key clear anthropic` removes it.
- **GUI entry:** The launcher (`viewer/shell/launcher.js`) adds an Anthropic
  API key setting and an agent selector (`Claude Code` / `OpenCode`). Submitting
  a key sends it over IPC to the host, which writes it via `adhoc key set` on
  stdin and replies only with status (`configured` / `not configured`). Opening
  a matter with OpenCode when no key is set prompts the user to enter one first.

## Container image, state and lockdown

- **Single image:** `container/Containerfile` installs the OpenCode standalone
  binary alongside Claude Code, keeping `adhoc setup`, `SETUP_VERSION`, and
  `setup_fingerprint()` unified. `container/adhoc-session` branches on the
  requested agent (`claude` vs. `opencode`).
- **Per-matter state:** OpenCode stores sessions and transcripts (which contain
  discovery document text) in SQLite along with config/cache under XDG
  directories. OpenCode sessions bind-mount `<matter>/opencode-home` (created
  `0700`, host-local, never synced) and point `XDG_DATA_HOME`,
  `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, and `XDG_CACHE_HOME` inside it.
  `claude-home/` is not mounted into OpenCode sessions, and `opencode-home/` is
  not mounted into Claude Code sessions.
  *(Note: on Windows and macOS, OpenCode's SQLite DB sits on Podman VM file
  sharing; see the SQLite-over-9p caveats in [WINDOWS.md](WINDOWS.md).)*
- **Managed configuration (`/etc/opencode/`):** Root-owned and read-only inside
  the image; in OpenCode V2, `/etc/opencode/` has the highest precedence and
  cannot be overridden by user or workspace config.
  - **`opencode.json`:**
    - Configures only the `anthropic` provider, with `settings.baseURL` pointed
      at `http://127.0.0.1:3129`, `settings.transport: "http"`, and a
      placeholder `ANTHROPIC_API_KEY`.
    - Sets `"update": "disable"`, `"snapshots": false` (avoids shadow git
      snapshots over `/matter/workspace`), and `"formatter": false`.
    - **`policies`** (hard-deny, non-overridable): deny all providers except
      `anthropic`; deny `webfetch:*`, `websearch:*`, `websearch.use: *`,
      `mcp.use: *`, `integration.connect: *`, `tool.use` for `question:*`;
      restrict `plugin.use` to only the system audit plugin.
    - **`permissions`:** Allow all remaining in-container tools
      (`action: "*", resource: "*", effect: "allow"`). The container is the
      isolation boundary (Principle 2), so v1 does not show per-tool approval
      modals.
    - **`instructions`:** Loads the matter instructions shared with
      `container/CLAUDE.md` so both harnesses follow the same rules.
  - **`agents/reader.md`:** Port of `container/agents/reader.md` translated to
    OpenCode V2 frontmatter (`mode: subagent`, `permissions` restricting edits
    to `parts/`).
  - **`plugins/adhoc-audit/`:** System plugin for fail-closed auditing (below).

## Audit logging

Claude Code uses `container/managed-settings.json` (`allowManagedHooksOnly`)
and `container/audit-hook block` to record prompts and tool calls fail-closed
to `ADHOC_AUDIT_SOCKET` ([CONTAINER.md](CONTAINER.md)).

OpenCode sessions preserve the same contract through two layers:

1. **In-container system plugin (`/etc/opencode/plugins/adhoc-audit/`):**
   - `session.hook("prompt")` → posts the prompt to `ADHOC_AUDIT_SOCKET`; throws
     if the audit API does not acknowledge, preventing admission.
   - `tool.hook("execute.before")` → posts the tool call to
     `ADHOC_AUDIT_SOCKET`; throws if unrecorded, blocking tool execution.
   - `tool.hook("execute.after")` → posts the tool outcome/result to
     `ADHOC_AUDIT_SOCKET`.
   - Protected from tampering by root ownership in `/etc/opencode/` and a
     `plugin.use` policy blocking workspace plugins.
2. **Host-side logging:** The host LLM gateway logs every upstream Anthropic
   API call to `<matter>/audit/` (`source: gateway`), and the launcher logs
   `session-start` (recording `agent: "opencode"`) and `session-end` as before.
   *(When synthetic GUI prompts are added after v1, `agent.rs` will also log
   them on the host before forwarding, since OpenCode's `prompt` hook does not
   run on synthetic messages.)*

## Minimal v1 chat pane

In OpenCode mode, `adhoc-viewer` mounts a new `viewer/shell/chat.js` pane in
the existing `#dock` column and `#dock-split` splitter instead of `term.js` /
`xterm.js`:

- **Header:** Session selector (`New chat` plus existing sessions in this
  matter from `GET /api/session`, defaulting to resuming the latest or starting
  fresh) and busy/connection status.
- **Notices banner:** Displays the same startup notices (`setup_note`, pending
  purges) that `term.rs` prints via `--banner`.
- **Transcript:** Plain-text rendering of user and assistant turns (no HTML
  rendering or script execution required in v1; markdown rendering can be added
  later using the viewer's existing sanitization rules), streaming live via
  `session.text.delta`.
- **Live status area:** Compact status lines driven by SSE events so long
  discovery tasks are visible while running:
  - tool calls (`session.tool.called`, `session.tool.progress`,
    `session.tool.success`, `session.tool.failed`),
  - background shell jobs and `reader` subagents (`experimental.job.updated`
    and child session events),
  - retries and context compaction (`session.retry.scheduled`,
    `session.compaction.started` / `ended`).
- **Input bar:** Multiline text box, Send button / shortcut, and a
  **Stop / Interrupt** button (`POST /api/session/{id}/interrupt`).
- **Drag-and-drop loose files:** Reuses the viewer's existing `DragDropEvent`
  handler (`viewer/src/main.rs`, `viewer/src/files.rs`): dropping files onto
  the chat pane copies them into `workspace/files/uploads/` and inserts their
  `/matter/workspace/files/uploads/…` paths into the text box without sending.

## Shown in the chat (#129)

In the chat, the agent can answer with a list, timeline, diagram or page
rather than in words: the `view` commands that open those in a pane take
`--inline` (`view list|timeline|graph|pane … --inline`). In an OpenCode
session (`ADHOC_AGENT=opencode`):

- **The command keeps it, not the viewer.** What would have been sent as a
  pane is written to `workspace/chat/inline/ID.json` (`view.save_inline`),
  and the command prints `{"inline": "i_…", …}`. Nothing is sent to the
  viewer then, so a conversation reopened later can draw it again.
- **The chat draws it where the command ran.** `chat.js` reads each shell
  command's output (live in `session.tool.success`, and in the stored
  messages when a conversation is opened); for a `view … --inline` command
  that printed an ID, it asks the host (`chat-inline`: `api::inline_pane`,
  which checks the ID's form and sanitizes the HTML as it does a pane's)
  and puts what `shell.js` draws (`adhoc.inlineElement`) in the transcript.
- **What it is in the chat.** A box with the kind and title, the page in an
  iframe up to 440 px tall (it scrolls past that), and **Open as a pane**.
  A row or a reference in it opens its document in a pane, one reused for
  everything opened from the chat.
- **Elsewhere** (Claude Code's terminal), `--inline` opens a pane as before,
  with a note saying so.

The instructions (`container/CLAUDE.md`) tell the agent to answer with it
and say in a sentence or two what it shows. In the first live run it also
listed the items in words; the command's reply now says not to.
With a pane above the chat (#130) the two can be used together; whether
both are wanted is open.

## Verify before building

Three OpenCode V2 behaviors to check in a quick container spike before wiring
up the full integration:

1. **Anthropic `baseURL` path:** Confirm whether `@opencode/ai/providers/anthropic`
   appends `/v1/messages` or `/messages` to `settings.baseURL` so `llm_gateway.py`
   routes requests cleanly.
2. **Offline `models.dev` startup:** Confirm `opencode serve` starts promptly
   under `--network none` when `models.dev` is unreachable, and whether
   Anthropic models need to be listed explicitly in `/etc/opencode/opencode.json`.
3. **Subagent audit hook coverage:** Confirm `tool.hook("execute.before")` and
   `tool.hook("execute.after")` fire for child subagent (`reader`) tool calls
   and that throwing inside `execute.before` / `prompt` cleanly aborts the call
   fail-closed.

## Decided

- OpenCode (MIT) as the open-source harness base, chosen for native
  non-blocking subagents, push-notified async background commands, and a
  client-server HTTP + SSE API.
- Vanilla Claude Code stays intact and unmodified as an option; both binaries
  are installed side-by-side in `container/Containerfile`.
- v1 is text in/out only, using the Anthropic API only.
- OpenCode runs inside the container (`--network none`); API keys stay on the
  host, stored per OS user account and injected by a host-side streaming
  HTTP→HTTPS gateway over `llm.sock`.
- `adhoc-viewer` connects to `opencode serve` over `svc-opencode.sock`
  (reusing the `svc-*.sock` / `bridge.py` transport) with a Rust SSE/IPC proxy
  (`agent.rs`), mounting `chat.js` in the existing `#dock` pane.
- Per-matter OpenCode state in `<matter>/opencode-home/`, separate from
  `claude-home/` and never synced.
- All in-container permissions allowed in v1 (`question` tool and all external
  web/MCP/provider access hard-denied via `/etc/opencode/opencode.json`
  `policies`).
- Fail-closed audit logging via a root-owned `/etc/opencode/plugins/adhoc-audit/`
  plugin plus host-side gateway logging.
- v1 chat UI includes plain-text streaming, live tool/subagent/job status,
  interrupt, new/resume session, startup notices, and drag-and-drop loose file
  paths; markdown rendering and renaming `claude`-specific identifiers are
  deferred.
