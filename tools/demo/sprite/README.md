# The demo's sprites

Each visitor to the web demo gets a [sprite](https://docs.fly.io/sprites/)
of their own. A sprite is a Linux VM with a public URL, and it can return to
a saved checkpoint. A sprite can't run the session container, so the sprite
itself is the sandbox. It holds what a session container would (adhocdocs,
the embedding model, OpenCode and its managed configuration), plus the demo
matter and the browser-only viewer. The visitor talks to Claude in the
viewer's OpenCode chat pane ([OPENCODE.md](../../../docs/OPENCODE.md)).

The demo uses OpenCode, not Claude Code. With an API key, the API refuses
interactive Claude Code's requests as "credit balance too low", though it
serves the same key's other requests. The chat pane also gives the page more
room to show Claude's answers.

Neither OpenCode nor the viewer's agents get a real API key. As in a
session container, they send the model's requests over HTTP to
`127.0.0.1:3129` with a placeholder key. The LLM gateway
(`adhocdocs.llm_gateway --upstream`) replaces it with the visit's token from
the [key proxy](../keyproxy/README.md) and forwards the requests there. The
key proxy allows Sonnet only, within the visit's budget and the month's cap.

| File | What it does |
|---|---|
| `setup.sh` | Runs on a fresh sprite, once: installs everything and the `demo` service. |
| `serve.py` | The `demo` service on :8080. Until a visit is given, it answers "getting ready". Then it starts the session: the matter's annotation and audit APIs, the LLM gateway to the key proxy, and the viewer with OpenCode's chat pane. |
| `session.sh` | The viewer's `--run` command: `opencode serve` in the matter's workspace, with the socket the viewer reaches it on. |
| `prepare.sh` | Run from your machine: makes a sprite with `setup.sh`, makes its URL public, and saves the checkpoint `ready`. |
| `update.sh` | Run from your machine: brings a prepared sprite's adhocdocs and viewer up to date (this checkout's HEAD, CI's viewer), faster than `prepare.sh`, and saves a new `ready`. |
| `visit.sh` | Run from your machine: starts a visit on a prepared sprite by hand, as the dispatcher will, and prints the link. |

## By hand

```sh
# the matter, seeded (spends a dollar or two of API credit)
uv run python tools/demo/build_matter.py /tmp/demo --seed --tar /tmp/demo.tar.gz

# a sprite, made ready (the viewer: CI's latest build on main, or --viewer PATH)
tools/demo/sprite/prepare.sh demo-1 /tmp/demo.tar.gz

# a visit: prints https://demo-1-….sprites.app/?token=…
KEYPROXY_ADMIN_TOKEN=… tools/demo/sprite/visit.sh demo-1 https://<keyproxy>.fly.dev

# afterwards, ready for the next visitor
sprite checkpoint list -s demo-1
sprite restore -s demo-1 <the ready checkpoint>
```

## A visit, from the sprite's side

1. The dispatcher restores the sprite to `ready`. The `demo` service starts
   (services start again after a restore or a cold wake), finds no visit,
   and answers "getting ready".
2. The dispatcher writes `/srv/visit.json`, with the visit's token from the
   key proxy, the proxy's URL, the link's own token, the minutes and the
   budget.
3. `serve.py` sees the file and starts the session. The viewer serves
   `https://<sprite>/?token=<the link's token>`. The first visit with it
   sets a cookie, and nothing is answered without one.
4. When the visit ends, the key proxy refuses its token, and the dispatcher
   restores `ready`. Nothing the visitor did is kept.

The [dispatcher](../dispatcher/README.md) does steps 1, 2 and 4. After each
restore it also sets the sprite's network policy again, because a restore
clears it: the key proxy is the only host a sprite can reach during a
visit. It also writes `/srv/front.json`, so the waiting page links back to
the front page for a visitor who returns after their visit has ended.

A restore saves a "pre-restore" checkpoint of what it replaces; the
dispatcher deletes those. After changing a sprite by hand, save a new
checkpoint commented `ready`: the dispatcher uses the newest one.
